# tray.py
import threading
from threading import Event
from pystray import Icon, MenuItem, Menu
from PIL import Image, ImageDraw, ImageFont
#from functools import partial
import os
import sys
import time
import psutil
#import ctypes
from difflib import get_close_matches
import subprocess  # Importieren Sie subprocess
import tempfile
import shutil

from metrics_store import metrics_store
from wmi_access import (
    connect_wmi, exec_query, initialize_com, query_wmi, uninitialize_com,
)

MONITOR_POLL_INTERVAL_SECONDS = 2.0
DRIVE_ICON_INITIAL_DELAY_SECONDS = 2.0
DRIVE_ICON_STAGGER_SECONDS = 0.5

from display_styles import (
    DRIVE_COLOR_RGB, get_drive_activity_color, gpu_key as make_gpu_key,
    gpu_temperature_available,
)




icons = {}
current_colors = {}
last_colors = {}
stop_events = {}
color_lock = threading.Lock()
icon_lock = threading.Lock()


COLOR_MAP = {
    name: (*rgb, 255) for name, rgb in DRIVE_COLOR_RGB.items()
}


def start_monitor_thread(target, *args, **kwargs):
    """Starts a daemon thread for a monitoring function that manages its own loop."""
    t = threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True)
    thread_refs.append(t)
    t.start()

shutdown_event = Event()
thread_refs = []
shutdown_requested = threading.Event()
_active_hardware_info = None
_active_display_mode = "tray"


def get_resource_path(relative_path: str) -> str:
    """Resolves resource paths for PyInstaller --onefile with fallback."""
    if hasattr(sys, '_MEIPASS'):
        base_path = sys._MEIPASS
    else:
        base_path = os.path.abspath(os.path.dirname(__file__))

    path = os.path.join(base_path, relative_path)
    if os.path.exists(path):
        return path

    # Fallback: Directory of the running executable
    exe_dir = os.path.abspath(os.path.dirname(sys.executable))
    path = os.path.join(exe_dir, relative_path)
    if os.path.exists(path):
        return path

    # Fallback: Current working directory
    path = os.path.abspath(relative_path)
    if os.path.exists(path):
        return path

    raise FileNotFoundError(f"Resource '{relative_path}' not found in any search path.")


try:
    font_path = get_resource_path("DePixelSchmal.otf")
except FileNotFoundError as e:
    print(f"[WARN] Font not found: {e}. Using fallback font.")
    font_path = None
    

def round_to_nearest_five(value):
    return int(round(value / 5.0) * 5)

def get_active_network_adapters(connection=None):
    """Return descriptions for network adapters with an active IP stack."""
    query = (
        "SELECT Description FROM Win32_NetworkAdapterConfiguration "
        "WHERE IPEnabled = TRUE"
    )
    return [
        str(nic.Description)
        for nic in query_wmi(query, connection)
        if getattr(nic, "Description", None)
    ]


def get_adapter_speeds(connection=None):
    """Return enabled network adapter speeds in bits per second."""
    query = "SELECT Name, NetEnabled, Speed FROM Win32_NetworkAdapter"
    speeds = {}
    for nic in query_wmi(query, connection):
        name = getattr(nic, "Name", None)
        speed = getattr(nic, "Speed", None)
        if name and getattr(nic, "NetEnabled", False) and speed:
            speeds[str(name)] = int(speed)
    return speeds

def find_best_match(name, candidates):
    matches = get_close_matches(name, candidates, n=1, cutoff=0.6)
    return matches[0] if matches else None

def create_text_icon(text, color=(255, 255, 255, 255), bg_color=(0, 0, 0, 0)):
    size = 77
    image = Image.new("RGBA", (size, size), bg_color)
    draw = ImageDraw.Draw(image)

    try:
        font = ImageFont.truetype(font_path, 29)
    except Exception:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), text, font=font) if hasattr(draw, 'textbbox') else font.getsize(text)
    text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    text_x = (size - text_w) // 2 - bbox[0]
    text_y = (size - text_h) // 2 - bbox[1]

    draw.text((text_x, text_y), text, font=font, fill=color)
    return image

def format_speed_custom(value_kb):
    units = ['kB/s', 'MB/s', 'GB/s']
    speed = value_kb
    unit_index = 0

    while speed >= 100 and unit_index < len(units) - 1:
        speed /= 1024
        unit_index += 1

    if speed < 10:
        display = f"{speed:.1f}"
    else:
        display = f"{min(round(speed), 99)}"

    return f"{display}\n{units[unit_index]}"

# drive icon
def get_color(read_active, write_active, read_mb=0, write_mb=0):
    """Compatibility wrapper around the shared tray/overlay drive color rule."""
    return get_drive_activity_color(read_mb, write_mb)


def _set_icon_color(key, color):
    with icon_lock:
        icon_data = icons.get(key)
        if icon_data:
            icon = icon_data["icon"]
            label = icon_data["label"]
            new_icon = create_icon(COLOR_MAP.get(color, (128, 128, 128)), label)
            try:
                icon.icon = new_icon
            except Exception as e:
                print(f"[WARN] Could not update icon for {key}: {e}")
            finally:
                with color_lock:
                    last_colors[key] = color

# Drive letter ICONS
def create_icon(color_rgb, label):
    size = 77
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    draw.ellipse((0, 0, size, size), fill=color_rgb)

    try:
        font = ImageFont.truetype(font_path, 55)
    except Exception:
        font = ImageFont.load_default()

    if hasattr(draw, 'textbbox'):
        bbox = draw.textbbox((0, 0), label, font=font)
    else:
        width, height = font.getsize(label)
        bbox = (0, 0, width, height)

    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    text_x = (size - text_w) / 2
    text_y = (size - text_h) / 2 - bbox[1]

    brightness = sum(color_rgb) / 3
    text_color = (0, 0, 0, 255) if brightness > 130 else (255, 255, 255, 255)

    draw.text((text_x, text_y), label, font=font, fill=text_color)
    return image
    
def update_tray_color(key, color):
    with color_lock:
        old_color = current_colors.get(key)
        if old_color == color:
            return
        current_colors[key] = color



def _icon_updater(key, stop_event):
    while not stop_event.is_set():
        with color_lock:
            color = current_colors.get(key, "gray")
            last_color = last_colors.get(key)

        if color != last_color:
            try:
                _set_icon_color(key, color)
            except Exception as e:
                print(f"[WARN] Icon update failed for {key}: {e}")

        stop_event.wait(0.2)



# gradient color bar ICON: cpu, ram, gpu, vram, temp
def get_gradient_color(percent):
    """
    Gibt eine Farbe für den gegebenen Prozentwert aus einem Regenbogenverlauf zurück:
    0% -> grün, 50% -> gelb, 100% -> rot
    """
    if percent <= 50:
        # Grün → Gelb
        ratio = percent / 50.0
        r = int(COLOR_MAP["green"][0] + ratio * (COLOR_MAP["yellow"][0] - COLOR_MAP["green"][0]))
        g = int(COLOR_MAP["green"][1] + ratio * (COLOR_MAP["yellow"][1] - COLOR_MAP["green"][1]))
        b = int(COLOR_MAP["green"][2] + ratio * (COLOR_MAP["yellow"][2] - COLOR_MAP["green"][2]))
    else:
        # Gelb → Rot
        ratio = (percent - 50) / 50.0
        r = int(COLOR_MAP["yellow"][0] + ratio * (COLOR_MAP["red"][0] - COLOR_MAP["yellow"][0]))
        g = int(COLOR_MAP["yellow"][1] + ratio * (COLOR_MAP["red"][1] - COLOR_MAP["yellow"][1]))
        b = int(COLOR_MAP["yellow"][2] + ratio * (COLOR_MAP["red"][2] - COLOR_MAP["yellow"][2]))

    return (r, g, b, 255)


def create_bar_icon(percent, label, color=None):
    """
    Erstellt ein Balken-Icon mit Regenbogen-Farbverlauf.
    0% → unten grün, 50% → mitte gelb, 100% → oben rot
    """
    size = 77
    margin = 4
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    # Balkengröße
    bar_width = size - 2 * margin
    bar_height = int((percent / 100.0) * size)
    bar_x0 = margin
    bar_x1 = size - margin
    bar_y_bottom = size - 1
    bar_y_top = bar_y_bottom - bar_height + 1

    # Farbverlauf zeichnen
    for i in range(bar_height):
        rel_percent = (i / bar_height) * percent
        line_color = get_gradient_color(rel_percent)
        y = bar_y_bottom - i
        draw.line([(bar_x0, y), (bar_x1, y)], fill=line_color)

    # Label zeichnen
    try:
        font = ImageFont.truetype(font_path, 30)
    except:
        font = ImageFont.load_default()

    draw.text((2, 2), label, font=font, fill=(255, 255, 255, 255))

    return image



def _on_quit(icon_inst=None, item=None):
    print("[INFO] Beenden eingeleitet...")

    # 1. Stop-Flag setzen und Threads sauber beenden
    shutdown_event.set()
    for t in thread_refs:
        if t.is_alive():
            t.join(timeout=2.1)
    print("[INFO] Alle Threads beendet.")

    # 2. Tray-Icons stoppen
    stop_all_tray_icons()
    print("[INFO] Alle Trays beendet.")
    
    time.sleep(0.1)
    shutdown_requested.set()


def _on_restart(icon_inst=None, item=None):
    print("[INFO] Neustart eingeleitet...")

    # 1. Stop-Flag setzen und Threads sauber beenden
    shutdown_event.set()
    for t in thread_refs:
        t.join(timeout=2.1)
    print("[INFO] Alle Threads beendet.")

    # 2. Tray-Icons stoppen
    stop_all_tray_icons()
    time.sleep(0.1)

    base_dir = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    candidates = [os.path.join(getattr(sys, "_MEIPASS", base_dir), "startdir.txt"),
                  os.path.join(base_dir, "startdir.txt")]
    startdir_path = next((path for path in candidates if os.path.isfile(path)), candidates[0])
    print("[INFO] Start Folder lesen")
    try:
        with open(startdir_path, "r", encoding="utf-8") as f:
            executable_path = f.readline().strip()
        if not os.path.isfile(executable_path):
            raise FileNotFoundError(f"EXE nicht gefunden: {executable_path}")
    except Exception as e:
        print(f"[ERROR] Fehler beim Lesen der startdir.txt: {e}")
        if icon_inst:
            icon_inst.stop()
        shutdown_requested.set()
        return

    exe_dir = os.path.dirname(executable_path)
    
    time.sleep(0.1)
    try:
        print(f"[INFO] Starte EXE erneut (via subprocess.Popen): {executable_path}")

        env = os.environ.copy()
        env["RESTART_COUNT"] = str(int(env.get("RESTART_COUNT", "0")) + 1)
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1" 

        subprocess.Popen(
            [executable_path],
            cwd=exe_dir,
            env=env,
            close_fds=True,
            shell=False
        )

        print(f"[INFO] EXE gestartet!")
    except Exception as e:
        print(f"[ERROR] Fehler beim Start via Popen: {e}")
        shutdown_requested.set()
        return
    print("[INFO] Old Instance EXIT")
    time.sleep(0.5)
    shutdown_requested.set()




def stop_all_tray_icons():
    for icon in icons.values():
        try:
            if icon["icon"].visible:
                icon["icon"].visible = False
                icon["icon"].stop()
        except Exception as e:
            print(f"[WARN] Icon-Stop fehlgeschlagen: {e}")
    time.sleep(0.1) 
    for event in stop_events.values():
        event.set()

def update_tray_tooltip(key, tooltip_text):
    icon_data = icons.get(key)
    if icon_data:
        icon = icon_data["icon"]
        try:
            icon.title = tooltip_text[:127]
        except Exception as e:
            print(f"[WARN] Tooltip konnte nicht gesetzt werden für {key}: {e}")

def remove_tray_icon(key: str) -> None:
    """Stop and remove a metric icon that has no supported reading."""
    with icon_lock:
        icon_data = icons.pop(key, None)
    stop_event = stop_events.pop(key, None)
    if stop_event is not None:
        stop_event.set()
    if icon_data is None:
        return
    icon = icon_data.get("icon")
    if icon is not None:
        try:
            try:
                icon.visible = False
            except Exception:
                pass
            icon.stop()
        except Exception as exc:
            print(f"[WARN] Could not stop unsupported metric icon {key}: {exc}")

def update_net_icons(
    adapter_name, send_kb, recv_kb, selected_components,
    publish_metrics=True, directions=("SEND", "RECV"),
):
    if publish_metrics:
        metrics_store.update("network", adapter_name, {
            "send_kb_s": max(0.0, float(send_kb)),
            "recv_kb_s": max(0.0, float(recv_kb)),
        })
    if _active_display_mode != "tray":
        return

    menu = Menu(
        MenuItem("Restart", lambda icon_inst, item: _on_restart(icon_inst, item)),
        MenuItem("Exit", lambda icon_inst, item: _on_quit(icon_inst, item))
    )

    def update_icon(direction, value_kb):
        if not selected_components['network']:
            return

        if value_kb < 10:
            value_kb = 0

        key = f"NET_{adapter_name}, Direction: {direction}"
        text_with_linebreak = f"{'U ' if direction == 'SEND' else 'D '}{format_speed_custom(value_kb)}"
        speed_parts = format_speed_custom(value_kb).split("\n")
        text_no_linebreak = f"{speed_parts[0]} {speed_parts[1]}" if len(speed_parts) == 2 else format_speed_custom(value_kb)

        image = create_text_icon(text_with_linebreak)
        if key not in icons:
            icon = Icon(key, image, menu=menu)
            icons[key] = {"icon": icon, "label": key}
            print(f"Created Network icon {key}")
            icon.run_detached()
        else:
            icons[key]["icon"].icon = image
            # Set tooltip using the update_tray_tooltip function
            tooltip = f"{adapter_name} {'Upload' if direction == 'SEND' else 'Download'}: {text_no_linebreak}"
            tooltip = tooltip[:127] # falls percpu=True (tooltips max128 zeichen)
            update_tray_tooltip(key, tooltip)

    values = {"SEND": send_kb, "RECV": recv_kb}
    for direction in directions:
        update_icon(direction, values[direction])



def network_icon_registration_order(adapter_names):
    """Return network icon creation order for visible SEND/RECV adapter groups."""
    adapters = sorted({str(name) for name in adapter_names if name}, reverse=True)
    return [
        (adapter, direction)
        for adapter in adapters
        for direction in ("RECV", "SEND")
    ]


def gpu_icon_registration_order(gpus):
    """Return GPUs in reverse of their desired visible order."""
    return list(reversed(list(gpus.items())))


def initialize_network_tray_icons(adapter_names, selected_components, network_metrics=None):
    """Register network icons in reverse order of their desired visible order."""
    if _active_display_mode != "tray" or not selected_components.get("network"):
        return

    network_metrics = network_metrics or {}
    for adapter_name, direction in network_icon_registration_order(adapter_names):
        metric = network_metrics.get(adapter_name, {})
        # Visible order is SEND then RECV; register RECV before SEND.
        update_net_icons(
            adapter_name,
            float(metric.get("send_kb_s") or 0.0),
            float(metric.get("recv_kb_s") or 0.0),
            selected_components,
            publish_metrics=False,
            directions=(direction,),
        )


def sort_selected_drives(drive_selections, device_map=None):
    """Return the desired visible order: C: first, then letters ascending."""
    selections = list(drive_selections or [])

    def drive_letter(selection):
        return str(selection[1]).strip().rstrip(":\\/ ").upper()

    c_drives = [item for item in selections if drive_letter(item) == "C"]
    other_drives = [item for item in selections if drive_letter(item) != "C"]

    # This function describes the order the user must SEE in the notification
    # area: C first, followed by the remaining drive letters A -> Z.
    # start_drive_icons() reverses this list because, after the fixed first
    # icon, later registrations are inserted nearer the anchor and reverse order.
    c_drives.sort(key=lambda item: str(item[0]).upper())
    other_drives.sort(
        key=lambda item: (drive_letter(item), str(item[0]).upper())
    )
    return c_drives + other_drives


def start_drive_icons(
    hardware_info,
    device_map,
    drive_selections,
    anchor_ready_event=None,
    drives_ready_event=None,
):
    """Register drive icons after the first anchor icon, with a delayed stagger."""
    # sort_selected_drives() defines the order users should SEE in Explorer.
    # The first tray icon is a fixed anchor. Each later icon is placed directly
    # after it, so the drive queue must be reversed to display C:, D:, E: ... .
    visible_drive_order = sort_selected_drives(drive_selections, device_map)
    registration_order = list(reversed(visible_drive_order))
    if not registration_order:
        if drives_ready_event is not None:
            drives_ready_event.set()
        return

    def load_drive_icons():
        try:
            # CPU (or the first selected metric) is registered as the anchor.
            # Only then does the dedicated two-second drive grace period start.
            if anchor_ready_event is not None:
                while not shutdown_event.is_set():
                    if anchor_ready_event.wait(0.1):
                        break
                if shutdown_event.is_set():
                    return

            if shutdown_event.wait(DRIVE_ICON_INITIAL_DELAY_SECONDS):
                return

            print("Starting tray icons for selected drives...")
            menu = Menu(
                MenuItem("Restart", lambda icon_inst, item: _on_restart(icon_inst, item)),
                MenuItem("Exit", lambda icon_inst, item: _on_quit(icon_inst, item)),
            )

            for index, (dev, part) in enumerate(registration_order):
                if shutdown_event.is_set():
                    break

                icon_label = str(part).strip().rstrip(":\\/ ")
                icon_key = f"{dev}_{part}"
                icon_title = f"{index}_SmartTaskTool_{icon_label}"

                try:
                    image = create_icon(COLOR_MAP["gray"], icon_label)
                    icon = Icon(icon_title, image, menu=menu)
                    icons[icon_key] = {"icon": icon, "label": icon_label}
                    current_colors[icon_key] = "gray"
                    last_colors[icon_key] = None
                    stop_event = threading.Event()
                    stop_events[icon_key] = stop_event

                    icon.run_detached()
                    threading.Thread(
                        target=_icon_updater,
                        args=(icon_key, stop_event),
                        daemon=True,
                    ).start()
                    print(f"Created drive tray icon: {icon_label}")
                except Exception as exc:
                    print(f"[WARN] Could not create tray icon for {icon_label}: {exc}")

                if index < len(registration_order) - 1:
                    if shutdown_event.wait(DRIVE_ICON_STAGGER_SECONDS):
                        break

            print("Drive tray icon registration finished.")
        finally:
            if drives_ready_event is not None:
                drives_ready_event.set()

    # Keep the synchronized hardware polling worker free to start immediately.
    # The drive icons are registered after a short grace period in a separate
    # tracked worker, with one half-second gap between registrations.
    start_monitor_thread(load_drive_icons)


def start_tray_monitoring(
    hardware_info: dict,
    selected_components: dict,
    display_mode: str = "tray",
) -> None:
    """Start one synchronized polling worker for every selected monitor."""
    if not isinstance(selected_components, dict):
        raise ValueError("selected_components muss ein Dictionary sein")

    expected_keys = ["cpu", "ram", "gpu", "network", "drives"]
    for key in expected_keys:
        if key not in selected_components:
            raise KeyError(f"selected_components fehlt: '{key}'")
        value = selected_components[key]
        if key == "drives":
            if not isinstance(value, list):
                raise TypeError(f"'{key}' muss eine Liste sein.")
            if not all(isinstance(item, tuple) and len(item) == 2 for item in value):
                raise ValueError(f"Jedes Element in '{key}' muss ein Tuple mit zwei Elementen sein.")
        elif not isinstance(value, bool):
            raise TypeError(f"'{key}' muss ein Boolean sein.")

    if display_mode not in {"tray", "overlay"}:
        raise ValueError(f"Unsupported display mode: {display_mode!r}")

    global _active_hardware_info, _active_display_mode
    _active_hardware_info = hardware_info
    _active_display_mode = display_mode
    metrics_store.clear()
    print(
        f"Starting monitoring in {display_mode} mode "
        f"(all metrics every {MONITOR_POLL_INTERVAL_SECONDS:g}s)..."
    )

    menu = None
    if display_mode == "tray":
        menu = Menu(
            MenuItem("Restart", lambda icon_inst, item: _on_restart(icon_inst, item)),
            MenuItem("Exit", lambda icon_inst, item: _on_quit(icon_inst, item)),
        )

    gpu_info_list = selected_components.get("gpu_info", hardware_info.get("gpu_info", []))
    selected_gpu_ids = {gpu["id"] for gpu in gpu_info_list if gpu.get("id")}
    gpu_backend = hardware_info.get("_gpu_backend")

    # The first registered icon is the fixed ordering anchor (CPU when selected).
    # Drives follow after their dedicated two-second delay; remaining icons are
    # then registered in reverse of their desired visible order.
    anchor_icon_ready = threading.Event()
    drive_icons_ready = threading.Event()
    secondary_icons_initialized = False
    if not any(selected_components[name] for name in ("cpu", "ram", "gpu", "network")):
        anchor_icon_ready.set()
    if not selected_components["drives"]:
        drive_icons_ready.set()

    def render_cpu_icon(metric: dict | None) -> None:
        if display_mode != "tray" or not metric:
            return
        percent = float(metric.get("percent") or 0.0)
        key = "CPU_USAGE"
        image = create_bar_icon(percent, "CPU")
        if key not in icons:
            icon = Icon(key, image, menu=menu)
            icons[key] = {"icon": icon, "label": "CPU"}
            threading.Thread(target=icon.run, daemon=True).start()
        else:
            icons[key]["icon"].icon = image
        core_values = metric.get("core_percentages") or []
        tooltip = f"{len(core_values)} Cores: " + " | ".join(
            f"{float(value):.0f}%" for value in core_values
        )
        update_tray_tooltip(key, tooltip[:127])

    def render_ram_icon(metric: dict | None) -> None:
        if display_mode != "tray" or not metric:
            return
        percent = float(metric.get("percent") or 0.0)
        key = "RAM_USAGE"
        image = create_bar_icon(percent, "RAM")
        if key not in icons:
            icon = Icon(key, image, menu=menu)
            icons[key] = {"icon": icon, "label": "RAM"}
            threading.Thread(target=icon.run, daemon=True).start()
        else:
            icons[key]["icon"].icon = image
        tooltip = (
            f"RAM {float(metric.get('used_gb') or 0.0):.0f} / "
            f"{float(metric.get('total_gb') or 0.0):.0f} GB"
        )
        update_tray_tooltip(key, tooltip)

    def normalize_gpu(gpu: dict) -> tuple[str, dict]:
        """Convert one provider reading into the shared GPU metric format."""
        vendor = str(gpu.get("vendor", "")).lower()
        gpu_index = gpu.get("index", 0)
        gpu_key = make_gpu_key(vendor, gpu_index)
        mem_used = gpu.get("memory_used_bytes")
        mem_total = gpu.get("memory_total_bytes")
        temp = gpu.get("temperature_c")
        temp_limit = gpu.get("temperature_limit_c")
        util = gpu.get("utilization_percent")
        return gpu_key, {
            "name": gpu.get("name") or f"GPU {gpu_key}",
            "backend": gpu.get("backend", "unknown"),
            "memory_kind": gpu.get("memory_kind", "dedicated"),
            "metric_sources": dict(gpu.get("metric_sources") or {}),
            "utilization_percent": float(util) if util is not None else None,
            "memory_used_mb": float(mem_used) / 1024**2 if mem_used is not None else None,
            "memory_total_mb": float(mem_total) / 1024**2 if mem_total is not None else None,
            "temperature_c": float(temp) if gpu_temperature_available(temp) else None,
            "temperature_limit_c": float(temp_limit) if temp_limit is not None else None,
        }

    def render_gpu_icons(gpus: dict[str, dict], reverse_registration: bool = True) -> None:
        if display_mode != "tray":
            return

        gpu_items = gpu_icon_registration_order(gpus) if reverse_registration else list(gpus.items())
        for gpu_key, metric in gpu_items:
            gpu_name = metric.get("name") or f"GPU {gpu_key}"
            updated: set[str] = set()
            sources = metric.get("metric_sources") or {}

            def update_metric(suffix: str, label: str, percent: float, tooltip: str) -> None:
                key = f"GPU_{gpu_key}_{suffix}"
                updated.add(key)
                bounded = round_to_nearest_five(max(0.0, min(100.0, percent)))
                image = create_bar_icon(bounded, label)
                if key not in icons:
                    icon = Icon(key, image, menu=menu)
                    icons[key] = {"icon": icon, "label": label}
                    threading.Thread(target=icon.run, daemon=True).start()
                else:
                    icons[key]["icon"].icon = image
                update_tray_tooltip(key, tooltip[:127])

            temp = metric.get("temperature_c")
            reported_limit = metric.get("temperature_limit_c")
            temp_limit = reported_limit or 100.0
            if gpu_temperature_available(temp):
                temp_percent = (
                    (max(30.0, min(float(temp), float(temp_limit))) - 30.0)
                    / (float(temp_limit) - 30.0) * 100.0
                ) if float(temp_limit) > 30 else 0.0
                source = sources.get("temperature", metric.get("backend", "unknown"))
                limit_text = f" / {reported_limit:.0f} °C" if reported_limit else ""
                update_metric(
                    "TEMP", f"T{gpu_key}", temp_percent,
                    f"{gpu_name}\nT{gpu_key}: {float(temp):.0f} °C{limit_text} [{source}]",
                )

            mem_used = metric.get("memory_used_mb")
            mem_total = metric.get("memory_total_mb")
            if mem_used is not None and mem_total is not None and mem_total > 0:
                shared = metric.get("memory_kind") == "shared"
                label, memory_name = ("SH", "Shared") if shared else ("VR", "VRAM")
                source = sources.get("memory", metric.get("backend", "unknown"))
                update_metric(
                    "VRAM", f"{label}{gpu_key}", float(mem_used) / float(mem_total) * 100.0,
                    f"{gpu_name}\n{memory_name} {gpu_key}: {float(mem_used):.0f}/{float(mem_total):.0f} MB [{source}]",
                )

            util = metric.get("utilization_percent")
            if util is not None:
                source = sources.get("utilization", metric.get("backend", "unknown"))
                update_metric(
                    "LOAD", f"GPU{gpu_key}", float(util),
                    f"{gpu_name}\nGPU{gpu_key}: {float(util):.0f}% [{source}]",
                )

            # Previously available counters must not freeze on stale values.
            for suffix in ("LOAD", "TEMP", "VRAM"):
                key = f"GPU_{gpu_key}_{suffix}"
                if key in icons and key not in updated:
                    if suffix == "TEMP":
                        # Unsupported/missing/zero temperature is not a metric
                        # indicator. Remove it instead of showing a stale "--".
                        remove_tray_icon(key)
                    else:
                        icons[key]["icon"].icon = create_text_icon(
                            f"{icons[key]['label']}\n--"
                        )
                        update_tray_tooltip(key, f"{gpu_name}\n{suffix} unavailable")

    def render_anchor_icon(cycle: dict, adapter_map: dict) -> bool:
        """Create the first visible icon, which anchors subsequent tray ordering."""
        if display_mode != "tray":
            return False

        if selected_components["cpu"]:
            if cycle.get("cpu"):
                render_cpu_icon(cycle["cpu"])
                return "CPU_USAGE" in icons
            return False

        if selected_components["ram"]:
            if cycle.get("ram"):
                render_ram_icon(cycle["ram"])
                return "RAM_USAGE" in icons
            return False

        if selected_components["gpu"] and cycle.get("gpus"):
            # Use the first available metric from the first detected GPU as
            # the anchor. Other GPU indicators are created after the drive queue.
            for gpu_key, metric in cycle["gpus"].items():
                gpu_name = metric.get("name") or f"GPU {gpu_key}"
                util = metric.get("utilization_percent")
                if util is not None:
                    suffix, label, percent = "LOAD", f"GPU{gpu_key}", float(util)
                    tooltip = f"{gpu_name}\nGPU{gpu_key}: {float(util):.0f}%"
                else:
                    used = metric.get("memory_used_mb")
                    total = metric.get("memory_total_mb")
                    if used is not None and total is not None and total > 0:
                        shared = metric.get("memory_kind") == "shared"
                        suffix = "VRAM"
                        label = f"{'SH' if shared else 'VR'}{gpu_key}"
                        percent = float(used) / float(total) * 100.0
                        tooltip = f"{gpu_name}\n{'Shared' if shared else 'VRAM'} {gpu_key}: {used:.0f}/{total:.0f} MB"
                    else:
                        temp = metric.get("temperature_c")
                        if not gpu_temperature_available(temp):
                            continue
                        limit = metric.get("temperature_limit_c") or 100.0
                        suffix, label = "TEMP", f"T{gpu_key}"
                        percent = ((max(30.0, min(float(temp), float(limit))) - 30.0) / (float(limit) - 30.0) * 100.0) if limit > 30 else 0.0
                        tooltip = f"{gpu_name}\nT{gpu_key}: {float(temp):.0f} °C"
                key = f"GPU_{gpu_key}_{suffix}"
                image = create_bar_icon(round_to_nearest_five(max(0.0, min(100.0, percent))), label)
                icon = Icon(key, image, menu=menu)
                icons[key] = {"icon": icon, "label": label}
                icon.run_detached()
                update_tray_tooltip(key, tooltip[:127])
                return True

        if selected_components["network"] and adapter_map:
            first_adapter = sorted(adapter_map)[0]
            update_net_icons(
                first_adapter, 0.0, 0.0, selected_components,
                publish_metrics=False, directions=("SEND",),
            )
            return f"NET_{first_adapter}, Direction: SEND" in icons

        return False

    def setup_wmi():
        """Initialize COM and connect to WMI once on the unified worker."""
        if not (selected_components["network"] or selected_components["drives"]):
            return None, None, {}

        pythoncom = initialize_com()
        try:
            connection = connect_wmi()
            speeds = get_adapter_speeds(connection) if selected_components["network"] else {}
            active = get_active_network_adapters(connection) if selected_components["network"] else []
            adapter_map = {
                name: find_best_match(name, list(speeds.keys())) for name in active
            }
            # Network icons are registered later by the ordered tray queue.
            return pythoncom, connection, adapter_map
        except Exception:
            uninitialize_com(pythoncom)
            raise

    def monitor_loop() -> None:
        """Poll every selected backend on one common two-second cadence."""
        nonlocal secondary_icons_initialized
        pythoncom = None
        wmi_connection = None
        adapter_map = {}
        wmi_ready = False
        previous_disk: dict[str, tuple[int, int]] = {}
        previous_network: dict[str, tuple[int, int]] = {}
        previous_wmi_sample_at: float | None = None

        # Prime psutil's non-blocking CPU percentage baseline. No metric is
        # published until the first complete, synchronized two-second cycle.
        if selected_components["cpu"]:
            try:
                psutil.cpu_percent(interval=None, percpu=True)
            except Exception as exc:
                print(f"[WARN] CPU counter initialization failed: {exc}")

        if selected_components["network"] or selected_components["drives"]:
            try:
                pythoncom, wmi_connection, adapter_map = setup_wmi()
                wmi_ready = True
            except Exception as exc:
                print(f"[WARN] WMI monitoring could not be initialized: {exc}")

        next_poll = time.monotonic() + MONITOR_POLL_INTERVAL_SECONDS
        try:
            while not shutdown_event.is_set():
                # Wait until the common sampling boundary. This makes the first
                # published cycle complete and keeps subsequent cycles aligned.
                now = time.monotonic()
                delay = max(0.0, next_poll - now)
                if shutdown_event.wait(delay):
                    break
                if shutdown_event.is_set():
                    break

                cycle_started = time.monotonic()
                cycle: dict = {
                    "cpu": None,
                    "ram": None,
                    "gpus": {},
                    "network": {},
                    "drives": {},
                }

                # CPU: one psutil call for all logical processors per cycle.
                if selected_components["cpu"]:
                    try:
                        core_values = psutil.cpu_percent(interval=None, percpu=True)
                        if not core_values:
                            raise RuntimeError("No per-core CPU readings were returned")
                        average = sum(core_values) / len(core_values)
                        cycle["cpu"] = {
                            "percent": float(round_to_nearest_five(average)),
                            "core_percentages": [float(value) for value in core_values],
                        }
                    except Exception as exc:
                        print(f"[WARN] CPU polling failed: {exc}")

                # RAM: read virtual memory once and reuse the same result.
                if selected_components["ram"]:
                    try:
                        memory = psutil.virtual_memory()
                        cycle["ram"] = {
                            "percent": float(round_to_nearest_five(memory.percent)),
                            "used_gb": float(memory.used / 1024**3),
                            "total_gb": float(memory.total / 1024**3),
                        }
                    except Exception as exc:
                        print(f"[WARN] RAM polling failed: {exc}")

                # Poll once and publish only the GPUs checked in the dialog.
                if selected_components["gpu"] and selected_gpu_ids and gpu_backend is not None:
                    try:
                        for gpu in gpu_backend.poll():
                            if gpu.get("id") not in selected_gpu_ids:
                                continue
                            gpu_key, metric = normalize_gpu(gpu)
                            cycle["gpus"][gpu_key] = metric
                    except Exception as exc:
                        print(f"[WARN] Unified GPU monitor failed; other monitoring continues: {exc}")

                # WMI is queried in this same cycle/thread for both drive and
                # network counters. Rates use the actual sample duration.
                if wmi_ready and wmi_connection is not None:
                    try:
                        elapsed = (
                            max(0.001, cycle_started - previous_wmi_sample_at)
                            if previous_wmi_sample_at is not None
                            else MONITOR_POLL_INTERVAL_SECONDS
                        )

                        if selected_components["drives"]:
                            try:
                                perf_disks = {
                                    str(disk.Name).upper(): disk
                                    for disk in exec_query(
                                        wmi_connection,
                                        "SELECT Name, DiskReadBytesPerSec, DiskWriteBytesPerSec "
                                        "FROM Win32_PerfRawData_PerfDisk_LogicalDisk",
                                    )
                                }
                                for device, partition in selected_components["drives"]:
                                    disk = perf_disks.get(str(partition).upper())
                                    if disk is None:
                                        continue
                                    read_raw = int(disk.DiskReadBytesPerSec)
                                    write_raw = int(disk.DiskWriteBytesPerSec)
                                    previous = previous_disk.get(partition)
                                    if previous is None:
                                        read_rate = write_rate = 0.0
                                    else:
                                        read_diff = max(0, read_raw - previous[0])
                                        write_diff = max(0, write_raw - previous[1])
                                        read_rate = read_diff / elapsed / 1024**2
                                        write_rate = write_diff / elapsed / 1024**2
                                    previous_disk[partition] = (read_raw, write_raw)
                                    cycle["drives"][f"{device}|{partition}"] = {
                                        "device": device,
                                        "partition": partition,
                                        "read_mb_s": float(read_rate),
                                        "write_mb_s": float(write_rate),
                                    }
                            except Exception as exc:
                                print(f"[WARN] Drive counter polling failed: {exc}")

                        if selected_components["network"]:
                            try:
                                perf_interfaces = exec_query(
                                    wmi_connection,
                                    "SELECT Name, BytesSentPersec, BytesReceivedPersec "
                                    "FROM Win32_PerfRawData_Tcpip_NetworkInterface",
                                )
                                selected_adapter_names = list(adapter_map.keys())
                                for interface in perf_interfaces:
                                    interface_name = getattr(interface, "Name", None)
                                    if not interface_name:
                                        continue
                                    adapter_name = find_best_match(interface_name, selected_adapter_names)
                                    if not adapter_name:
                                        continue
                                    sent_raw = int(interface.BytesSentPersec)
                                    received_raw = int(interface.BytesReceivedPersec)
                                    previous = previous_network.get(adapter_name)
                                    if previous is None:
                                        send_rate = receive_rate = 0.0
                                    else:
                                        sent_diff = max(0, sent_raw - previous[0])
                                        received_diff = max(0, received_raw - previous[1])
                                        send_rate = sent_diff / elapsed / 1024
                                        receive_rate = received_diff / elapsed / 1024
                                    previous_network[adapter_name] = (sent_raw, received_raw)
                                    cycle["network"][adapter_name] = {
                                        "send_kb_s": float(send_rate),
                                        "recv_kb_s": float(receive_rate),
                                    }
                            except Exception as exc:
                                print(f"[WARN] Network counter polling failed: {exc}")

                        previous_wmi_sample_at = cycle_started
                    except Exception as exc:
                        print(f"[WARN] WMI monitoring cycle failed: {exc}")

                # Publish every metric group under one lock and one generation.
                sampled_at = time.monotonic()
                metrics_store.publish_snapshot(cycle, sampled_at=sampled_at)

                # Tray UI is only a presentation layer. It consumes exactly
                # the just-published cycle and never queries hardware itself.
                if display_mode == "tray":
                    # Register the anchor first. CPU is the normal anchor; if it
                    # is disabled, use the first selected component with a valid
                    # reading (RAM, GPU, then network).
                    if not anchor_icon_ready.is_set():
                        try:
                            if render_anchor_icon(cycle, adapter_map):
                                anchor_icon_ready.set()
                        except Exception as exc:
                            print(f"[WARN] Anchor tray icon rendering failed: {exc}")

                    # The delayed drive queue completes before the remaining
                    # icons are registered. This makes later additions land in
                    # the intended visual positions instead of splitting groups.
                    if anchor_icon_ready.is_set() and drive_icons_ready.is_set():
                        if not secondary_icons_initialized:
                            try:
                                adapter_names = set(adapter_map) | set(cycle["network"])
                                initialize_network_tray_icons(
                                    adapter_names, selected_components, cycle["network"]
                                )
                                render_gpu_icons(cycle["gpus"], reverse_registration=True)
                                if selected_components["ram"]:
                                    render_ram_icon(cycle["ram"])
                                secondary_icons_initialized = True
                            except Exception as exc:
                                print(f"[WARN] Secondary tray icon registration failed: {exc}")
                        else:
                            # Subsequent passes update existing icons. Reversed
                            # registration order also preserves ordering if a
                            # metric becomes available later.
                            if selected_components["gpu"]:
                                render_gpu_icons(cycle["gpus"], reverse_registration=True)
                            if selected_components["ram"]:
                                render_ram_icon(cycle["ram"])
                            for adapter_name in sorted(cycle["network"], reverse=True):
                                metric = cycle["network"][adapter_name]
                                update_net_icons(
                                    adapter_name, metric["send_kb_s"], metric["recv_kb_s"],
                                    selected_components, publish_metrics=False,
                                    directions=("RECV", "SEND"),
                                )

                    # CPU remains the anchor and is updated on every cycle.
                    if selected_components["cpu"] and cycle["cpu"] and "CPU_USAGE" in icons:
                        try:
                            render_cpu_icon(cycle["cpu"])
                        except Exception as exc:
                            print(f"[WARN] CPU tray rendering failed: {exc}")

                    for device, partition in selected_components["drives"]:
                        try:
                            key = f"{device}_{partition}"
                            metric = cycle["drives"].get(f"{device}|{partition}", {})
                            read_rate = float(metric.get("read_mb_s") or 0.0)
                            write_rate = float(metric.get("write_mb_s") or 0.0)
                            color = get_color(read_rate > 2.0, write_rate > 2.0, read_rate, write_rate)
                            update_tray_color(key, color)
                            update_tray_tooltip(
                                key,
                                f"{partition} R {read_rate:.1f} MB/s | W {write_rate:.1f} MB/s",
                            )
                        except Exception as exc:
                            print(f"[WARN] Drive tray rendering failed for {partition}: {exc}")

                # Advance on a fixed two-second cadence. If a slow backend
                # overruns, skip missed ticks instead of immediately polling again.
                next_poll += MONITOR_POLL_INTERVAL_SECONDS
                now = time.monotonic()
                while next_poll <= now:
                    next_poll += MONITOR_POLL_INTERVAL_SECONDS
        finally:
            # Never leave the drive loader waiting if the monitor worker exits
            # unexpectedly. It still observes shutdown_event before creation.
            anchor_icon_ready.set()
            if pythoncom is not None:
                try:
                    uninitialize_com(pythoncom)
                except Exception as exc:
                    print(f"[WARN] COM cleanup failed: {exc}")

    # Create drive icons once before the polling worker starts. Their colors
    # are updated from the same synchronized cycle as the other tray metrics.
    if display_mode == "tray" and selected_components["drives"]:
        start_drive_icons(
            hardware_info,
            hardware_info.get("drive_map", {}),
            selected_components["drives"],
            anchor_ready_event=anchor_icon_ready,
            drives_ready_event=drive_icons_ready,
        )

    start_monitor_thread(monitor_loop)
    print(f"All monitoring components started ({display_mode} mode).")
