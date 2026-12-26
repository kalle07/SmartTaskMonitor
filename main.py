"""Application entry point for SmartTaskMonitor."""
from __future__ import annotations

import os
import queue
import sys
import threading
import time

from config_store import get_config_path, load_config, save_config
from gui import MainFrame
from hardware import detect_hardware
from overlay import OverlayWindow
from tray import (
    _on_quit,
    _on_restart,
    shutdown_event,
    shutdown_requested,
    start_tray_monitoring,
)
from metrics_store import metrics_store


if sys.platform == "win32":
    import psutil
    try:
        psutil.Process(os.getpid()).nice(psutil.IDLE_PRIORITY_CLASS)
    except Exception as exc:
        print(f"[WARN] Could not set process priority: {exc}")


def save_exe_dir_to_meipass() -> None:
    """Persist the executable/script path for the existing tray Restart action."""
    try:
        if not hasattr(sys, "_MEIPASS"):
            return
        executable_path = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
        output_file = os.path.join(sys._MEIPASS, "startdir.txt")
        with open(output_file, "w", encoding="utf-8") as file:
            file.write(f"{executable_path}\n")
        print(f"[INFO] Restart path saved: {output_file}")
    except Exception as exc:
        print(f"[ERROR] Could not save restart path: {exc}")


def _has_monitoring_selection(selection: dict) -> bool:
    return any((
        selection.get("cpu"),
        selection.get("ram"),
        selection.get("gpu"),
        selection.get("network"),
        bool(selection.get("drives")),
    ))


def main() -> int:
    """Run selection and monitoring under one main-thread Tk event loop."""
    hardware_info = None
    app = None
    tray_thread = None
    overlay_window = None

    try:
        time.sleep(0.1)
        save_exe_dir_to_meipass()
        print("[DEBUG] Starting hardware detection...")
        hardware_info = detect_hardware()
        print("[DEBUG] Hardware detection finished.")

        # The events are process-global. Reset them before starting a fresh run.
        shutdown_event.clear()
        shutdown_requested.clear()

        result_queue: queue.Queue = queue.Queue()
        config_path = get_config_path()
        saved_config = load_config(config_path)
        app = MainFrame(
            hardware_info=hardware_info,
            result_queue=result_queue,
            saved_config=saved_config,
        )
        state = {"selection_received": False}

        def start_monitoring(selected_components: dict, display_mode: str) -> None:
            """Start polling workers; their return does not end the app session."""
            nonlocal tray_thread

            def run_monitor_setup() -> None:
                try:
                    start_tray_monitoring(
                        hardware_info, selected_components, display_mode=display_mode
                    )
                except Exception as exc:
                    print(f"[ERROR] Monitoring startup failed: {exc}", file=sys.stderr)
                    shutdown_requested.set()

            tray_thread = threading.Thread(
                target=run_monitor_setup, name="monitor-setup", daemon=False
            )
            tray_thread.start()

        def persist_overlay_position(position: dict[str, int]) -> None:
            """Persist the last manually positioned overlay location."""
            try:
                latest_config = load_config(config_path) or {}
                save_config(
                    {"display_mode": "overlay", "overlay_position": position},
                    config_path,
                    latest_config,
                )
            except Exception as exc:
                print(f"[WARN] Could not save overlay position: {exc}")

        def run_overlay_action(callback) -> None:
            """Keep potentially blocking shutdown/join work off the Tk thread."""
            threading.Thread(target=callback, name="overlay-action", daemon=True).start()

        def poll_lifecycle() -> None:
            """Poll queues/events using Tk's main-thread event loop only."""
            nonlocal overlay_window
            if shutdown_requested.is_set():
                if overlay_window is not None:
                    persist_overlay_position(overlay_window.get_position())
                    overlay_window.destroy()
                    overlay_window = None
                app.destroy()
                return

            if not state["selection_received"]:
                try:
                    selected_components = result_queue.get_nowait()
                except queue.Empty:
                    app.after(100, poll_lifecycle)
                    return

                state["selection_received"] = True
                display_mode = selected_components.pop("_display_mode", "tray")
                if display_mode not in {"tray", "overlay"}:
                    display_mode = "tray"
                should_persist = selected_components.pop("_persist_config", True)
                settings_snapshot = selected_components.pop("_settings_snapshot", None)
                if should_persist and isinstance(settings_snapshot, dict):
                    try:
                        save_config(settings_snapshot, config_path, saved_config)
                    except Exception as exc:
                        print(f"[WARN] Could not save selection config: {exc}")

                if not _has_monitoring_selection(selected_components):
                    app.destroy()
                    return

                if display_mode == "overlay":
                    try:
                        overlay_window = OverlayWindow(
                            app,
                            hardware_info,
                            selected_components,
                            metrics_store,
                            position=(settings_snapshot or {}).get("overlay_position"),
                            transparency_percent=(settings_snapshot or {}).get(
                                "overlay_transparency_percent", 30
                            ),
                            on_exit=lambda: run_overlay_action(_on_quit),
                            on_restart=lambda: run_overlay_action(_on_restart),
                            on_position_change=persist_overlay_position,
                        )
                    except Exception as exc:
                        print(f"[ERROR] Could not create monitoring overlay: {exc}", file=sys.stderr)
                        shutdown_requested.set()
                        app.after(100, poll_lifecycle)
                        return

                start_monitoring(selected_components, display_mode)

            # Do NOT use tray_thread.is_alive() as the application lifetime
            # condition. start_tray_monitoring() returns after creating the
            # long-running monitor/icon threads. Exit/Restart sets the event.
            app.after(100, poll_lifecycle)

        app.after(100, poll_lifecycle)
        app.mainloop()
        print("[INFO] Tk application closed.")

        if tray_thread and tray_thread.is_alive():
            tray_thread.join(timeout=3.0)
        return 0

    except KeyboardInterrupt:
        print("[INFO] Manually interrupted.")
        return 0
    except Exception as exc:
        print(f"[ERROR] Unexpected error: {exc}", file=sys.stderr)
        return 1
    finally:
        # Keep all Tk interpreter teardown on the thread that created the root.
        if overlay_window is not None:
            try:
                overlay_window.destroy()
            except Exception as exc:
                print(f"[WARN] Overlay cleanup failed: {exc}")

        if app is not None and not getattr(app, "_destroying", False):
            try:
                app.destroy()
            except Exception as exc:
                print(f"[WARN] Tk cleanup failed: {exc}")

        # GPU backend shutdown is centralized here instead of being called by
        # the tray callback as well, so NVML is not shut down twice.
        backend = hardware_info.get("_gpu_backend") if hardware_info else None
        if backend:
            try:
                backend.shutdown()
            except Exception as exc:
                print(f"[WARN] GPU backend shutdown failed: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
