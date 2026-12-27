"""Movable, resizable, always-on-top Tk overlay with compact metric tiles."""
from __future__ import annotations

import tkinter as tk
from tkinter import Menu
from typing import Any, Callable, Iterable

from display_styles import (
    drive_color_hex,
    drive_text_color,
    get_drive_activity_color,
    gpu_key,
    gpu_temperature_available,
)
from metrics_store import MetricsStore


_BG = "#171b24"
_PANEL = "#202633"
_TRACK = "#2c3544"
_FG = "#edf1f7"
_MUTED = "#aab4c3"
_BORDER = "#465166"
TILE_SIZE = 50
TILE_GAP = 4  # Two pixels of grid padding on each side.
TILE_PITCH = TILE_SIZE + TILE_GAP
MAX_TRANSPARENCY_PERCENT = 90
DEFAULT_TRANSPARENCY_PERCENT = 30


def sort_drive_selections(
    drives: Iterable[tuple[Any, Any]],
) -> list[tuple[Any, Any]]:
    """Return selected physical-drive/partition pairs in drive-letter order.

    Device enumeration can group partitions by physical disk, which may produce
    an overlay sequence such as E:, C:, D:, F:, H:.  The overlay is a visual
    list, so order it globally by logical drive letter instead.
    """
    normalized: list[tuple[Any, Any]] = []
    for item in drives:
        try:
            device, partition = item
        except (TypeError, ValueError):
            continue
        normalized.append((device, partition))

    def sort_key(item: tuple[Any, Any]) -> tuple[int, str, str]:
        device, partition = item
        value = str(partition).strip().rstrip(":").strip()
        first = value[:1].casefold()
        if first and first.isalpha():
            return (0, first, str(device).casefold())
        return (1, value.casefold(), str(device).casefold())

    return sorted(normalized, key=sort_key)


def clamp_transparency_percent(value: Any) -> int:
    """Normalize the user-facing transparency percentage to the supported range."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_TRANSPARENCY_PERCENT
    return max(0, min(MAX_TRANSPARENCY_PERCENT, int(round(value))))


def opacity_from_transparency(value: Any) -> float:
    """Convert transparency (0=opaque) to Tk's alpha (1=opaque)."""
    return 1.0 - clamp_transparency_percent(value) / 100.0


def gpu_indicator_labels(vendor: Any, gpu_index: Any, display_index: int) -> tuple[str, str, str]:
    """Return concise, unambiguous labels for GPU load, VRAM and temperature."""
    vendor_name = str(vendor).lower()
    return (
        f"{vendor_name}{gpu_index}",
        f"Vram{display_index}",
        f"Temp{display_index}",
    )


def cpu_metric_tooltip(metric: dict[str, Any] | None) -> str:
    """Show every logical-processor reading, matching the tray CPU tooltip."""
    core_values = (metric or {}).get("core_percentages") or []
    if not core_values:
        return "CPU core readings unavailable"
    values = " | ".join(f"{float(value):.0f}%" for value in core_values)
    return f"{len(core_values)} Cores: {values}"


def gpu_metric_tooltip(metric: dict[str, Any], field: str) -> str:
    """Describe a GPU tile and identify the provider used for that metric."""
    source_key = {
        "load": "utilization",
        "vram": "memory",
        "temp": "temperature",
    }.get(field)
    sources = metric.get("metric_sources") or {}
    source = sources.get(source_key) if source_key else None
    if not source:
        source = metric.get("backend", "unknown")

    name = metric.get("name") or "GPU"
    if field == "load":
        value = metric.get("utilization_percent")
        reading = f"GPU load: {value:.1f}%" if value is not None else "GPU load: unavailable"
    elif field == "vram":
        used = metric.get("memory_used_mb")
        total = metric.get("memory_total_mb")
        memory_name = "Shared memory" if metric.get("memory_kind") == "shared" else "VRAM"
        if used is not None and total is not None:
            reading = f"{memory_name}: {used:.0f} / {total:.0f} MB"
        else:
            reading = f"{memory_name}: unavailable"
    elif field == "temp":
        value = metric.get("temperature_c")
        reading = f"Temperature: {value:.1f} °C" if value is not None else "Temperature: unavailable"
    else:
        reading = "GPU metric unavailable"

    return f"{name}\n{reading}\nSource: {source}"


def _gradient_color(percent: float) -> str:
    """Match the tray icons' green-yellow-red utilization gradient."""
    percent = max(0.0, min(100.0, float(percent)))
    green = (0, 128, 0)
    yellow = (220, 220, 0)
    red = (128, 0, 0)
    if percent <= 50:
        ratio = percent / 50.0
        start, end = green, yellow
    else:
        ratio = (percent - 50.0) / 50.0
        start, end = yellow, red
    rgb = tuple(int(a + ratio * (b - a)) for a, b in zip(start, end))
    return "#%02x%02x%02x" % rgb


class IndicatorTile:
    """A fixed 50x50 utilization or drive-activity indicator."""

    def __init__(self, parent: tk.Widget, label: str, drive: bool = False) -> None:
        self.label = str(label)
        self.drive = drive
        self.canvas = tk.Canvas(
            parent,
            width=TILE_SIZE,
            height=TILE_SIZE,
            background=_BG,
            borderwidth=0,
            highlightthickness=0,
            takefocus=0,
        )
        self.canvas.grid_propagate(False)
        self._tooltip_text = ""
        self._tooltip_window: tk.Toplevel | None = None
        self._tooltip_after_id: str | None = None
        self.canvas.bind("<Enter>", self._schedule_tooltip)
        self.canvas.bind("<Leave>", self._hide_tooltip)
        if drive:
            self.draw_drive("--", 0.0, 0.0)
        else:
            self.draw("--", None)

    def set_tooltip(self, text: str) -> None:
        """Set the per-indicator detail displayed on hover."""
        self._tooltip_text = str(text or "")
        if self._tooltip_window is not None:
            for child in self._tooltip_window.winfo_children():
                if isinstance(child, tk.Label):
                    child.configure(text=self._tooltip_text)

    def _schedule_tooltip(self, event: tk.Event) -> None:
        self._hide_tooltip()
        if not self._tooltip_text:
            return
        x_root, y_root = event.x_root + 12, event.y_root + 14
        self._tooltip_after_id = self.canvas.after(
            350, lambda: self._show_tooltip(x_root, y_root)
        )

    def _show_tooltip(self, x_root: int, y_root: int) -> None:
        self._tooltip_after_id = None
        if not self._tooltip_text or not self.canvas.winfo_exists():
            return
        try:
            popup = tk.Toplevel(self.canvas)
            popup.wm_overrideredirect(True)
            popup.attributes("-topmost", True)
            label = tk.Label(
                popup,
                text=self._tooltip_text,
                justify="left",
                anchor="w",
                bg="#10151e",
                fg="#edf1f7",
                font=("Segoe UI", 8),
                padx=8,
                pady=5,
                relief="solid",
                bd=1,
                wraplength=340,
            )
            label.pack()
            popup.update_idletasks()
            screen_width = popup.winfo_screenwidth()
            screen_height = popup.winfo_screenheight()
            x = min(max(0, x_root), max(0, screen_width - popup.winfo_width()))
            y = min(max(0, y_root), max(0, screen_height - popup.winfo_height()))
            popup.geometry(f"+{x}+{y}")
            self._tooltip_window = popup
        except tk.TclError:
            self._tooltip_window = None

    def _hide_tooltip(self, _event: tk.Event | None = None) -> None:
        if self._tooltip_after_id is not None:
            try:
                self.canvas.after_cancel(self._tooltip_after_id)
            except tk.TclError:
                pass
            self._tooltip_after_id = None
        if self._tooltip_window is not None:
            try:
                self._tooltip_window.destroy()
            except tk.TclError:
                pass
            self._tooltip_window = None

    def draw(
        self,
        value_text: str,
        percent: float | None,
        detail_text: str | None = None,
    ) -> None:
        """Draw a utilization tile with the same gradient bar as tray icons."""
        canvas = self.canvas
        canvas.delete("all")
        canvas.create_rectangle(
            1, 1, TILE_SIZE - 1, TILE_SIZE - 1,
            fill=_PANEL, outline=_BORDER, width=1,
        )
        canvas.create_rectangle(
            4, 4, TILE_SIZE - 4, TILE_SIZE - 4,
            fill=_TRACK, outline="",
        )

        if percent is not None:
            bounded_percent = max(0.0, min(100.0, float(percent)))
            bottom = TILE_SIZE - 4
            available_height = TILE_SIZE - 8
            fill_height = int(round(available_height * bounded_percent / 100.0))
            for offset in range(fill_height):
                relative = ((offset + 1) / fill_height) * bounded_percent
                y = bottom - offset
                canvas.create_line(
                    4, y, TILE_SIZE - 4, y,
                    fill=_gradient_color(relative),
                )

        label_font_size = 7 if len(self.label) > 5 else 8
        canvas.create_text(
            TILE_SIZE // 2, 8, text=self.label,
            fill=_FG, font=("Segoe UI", label_font_size, "bold"),
            width=TILE_SIZE - 4, justify="center",
        )

        clean_value = str(value_text)[:10]
        value_font_size = 8 if len(clean_value) <= 5 else 7
        canvas.create_text(
            TILE_SIZE // 2, 27, text=clean_value,
            fill=_FG, font=("Segoe UI", value_font_size, "bold"),
        )
        if detail_text:
            canvas.create_text(
                TILE_SIZE // 2, 42, text=str(detail_text)[:10],
                fill=_FG, font=("Segoe UI", 6),
            )

    def draw_drive(
        self,
        partition: str,
        read_mb_s: float,
        write_mb_s: float,
    ) -> None:
        """Draw a solid tray-color drive tile with equal-size R/W values."""
        color_name = get_drive_activity_color(read_mb_s, write_mb_s)
        fill = drive_color_hex(color_name)
        text_fill = drive_text_color(color_name)
        canvas = self.canvas
        canvas.delete("all")
        canvas.create_oval(
            1, 1, TILE_SIZE - 1, TILE_SIZE - 1,
            fill=fill, outline=_BORDER, width=1,
        )
        canvas.create_text(
            TILE_SIZE // 2, 9, text=str(partition).strip(":")[:3],
            fill=text_fill, font=("Segoe UI", 7, "bold"),
        )
        # R and W intentionally use the exact same font and point size.
        rw_font = ("Segoe UI", 7, "bold")
        canvas.create_text(
            TILE_SIZE // 2, 23, text=f"R {read_mb_s:.1f}"[:7],
            fill=text_fill, font=rw_font,
        )
        canvas.create_text(
            TILE_SIZE // 2, 36, text=f"W {write_mb_s:.1f}"[:7],
            fill=text_fill, font=rw_font,
        )


class OverlayWindow:
    """Display shared readings in a draggable, horizontally resizable overlay."""

    def __init__(
        self,
        root: tk.Tk,
        hardware_info: dict[str, Any],
        selected_components: dict[str, Any],
        metrics: MetricsStore,
        position: dict[str, int] | None = None,
        transparency_percent: int = DEFAULT_TRANSPARENCY_PERCENT,
        on_exit: Callable[[], None] | None = None,
        on_restart: Callable[[], None] | None = None,
        on_position_change: Callable[[dict[str, int]], None] | None = None,
    ) -> None:
        self.root = root
        self.metrics = metrics
        self.selected_components = selected_components
        self.on_exit = on_exit or (lambda: None)
        self.on_restart = on_restart or (lambda: None)
        self.on_position_change = on_position_change or (lambda _position: None)
        self.transparency_percent = clamp_transparency_percent(transparency_percent)
        self._drag_offset: tuple[int, int] | None = None
        self._drag_moved = False
        self._resize_origin: tuple[int, int] | None = None
        self._closed = False
        self._collapsed = False
        self._tiles: dict[tuple[str, str, str], IndicatorTile] = {}
        self._tile_order: list[tuple[str, str, str]] = []
        self._gpu_temp_labels: dict[str, str] = {}
        self._columns = 1
        self._position_after_id: str | None = None
        self._refresh_after_id: str | None = None
        self._last_metrics_generation = -1

        self.window = tk.Toplevel(root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=_BG)
        try:
            self.window.attributes(
                "-alpha", opacity_from_transparency(self.transparency_percent)
            )
        except tk.TclError as exc:
            print(f"[WARN] Overlay transparency is unavailable: {exc}")
        self.window.protocol("WM_DELETE_WINDOW", self._request_exit)

        self.outer = tk.Frame(
            self.window, bg=_BG, bd=1, relief="solid",
            highlightthickness=1, highlightbackground=_BORDER,
        )
        self.outer.pack(fill="both", expand=True)

        self.header = tk.Frame(self.outer, bg=_PANEL, padx=6, pady=3)
        self.header.pack(fill="x")
        self.title_label = tk.Label(
            self.header, text="SMART MONITOR", bg=_PANEL, fg=_FG,
            font=("Segoe UI", 8, "bold"), anchor="w",
        )
        self.title_label.pack(side="left", fill="x", expand=True)
        self.collapse_button = tk.Button(
            self.header, text="–", width=2, command=self.toggle_collapsed,
            bg=_PANEL, fg=_FG, activebackground="#354153", activeforeground=_FG,
            relief="flat", bd=0, font=("Segoe UI", 9, "bold"),
        )
        self.collapse_button.pack(side="left", padx=(4, 1))
        self.exit_button = tk.Button(
            self.header, text="×", width=2, command=self._request_exit,
            bg=_PANEL, fg=_FG, activebackground="#743d48", activeforeground="white",
            relief="flat", bd=0, font=("Segoe UI", 9, "bold"),
        )
        self.exit_button.pack(side="left")

        self.body = tk.Frame(self.outer, bg=_BG, padx=3, pady=3)
        self.body.pack(fill="both", expand=False)
        self._build_tiles(hardware_info, selected_components)

        self.resize_footer = tk.Frame(self.outer, bg=_BG, height=10)
        self.resize_footer.pack(fill="x")
        self.resize_footer.pack_propagate(False)
        self.resize_grip = tk.Canvas(
            self.resize_footer, width=14, height=10, bg=_BG,
            borderwidth=0, highlightthickness=0, cursor="size_nw_se",
        )
        self.resize_grip.pack(side="right", padx=(0, 2))
        for offset in (3, 6, 9):
            self.resize_grip.create_line(
                13 - offset, 9, 13, 9 - offset,
                fill=_MUTED, width=1,
            )
        self.resize_grip.bind("<ButtonPress-1>", self._start_resize)
        self.resize_grip.bind("<B1-Motion>", self._resize)
        self.resize_grip.bind("<ButtonRelease-1>", self._end_resize)

        # Any passive part of the overlay can start a drag.  Motion/release
        # are bound at toplevel scope so dragging continues when the pointer
        # crosses another child widget. Buttons and the resize grip are excluded.
        self._bind_drag_area(self.outer)
        self.window.bind("<B1-Motion>", self._drag, add="+")
        self.window.bind("<ButtonRelease-1>", self._end_drag, add="+")
        self.title_label.bind(
            "<Double-Button-1>", lambda _event: self.toggle_collapsed(), add="+"
        )

        self.context_menu = Menu(self.window, tearoff=False)
        self.context_menu.add_command(label="Fewer columns", command=self._fewer_columns)
        self.context_menu.add_command(label="More columns", command=self._more_columns)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Restart", command=self.on_restart)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Exit", command=self._request_exit)
        self._bind_context_menu(self.outer)

        self.window.update_idletasks()
        self._apply_initial_position(position)
        self.refresh()

    def _build_tiles(
        self,
        hardware_info: dict[str, Any],
        selected_components: dict[str, Any],
    ) -> None:
        """Create one fixed-size tile for each selected metric field."""
        specs: list[tuple[str, str, str, str]] = []

        if selected_components.get("cpu"):
            specs.append(("cpu", "cpu", "percent", "CPU"))
        if selected_components.get("ram"):
            specs.append(("ram", "ram", "percent", "RAM"))

        if not hasattr(self, "_gpu_temp_labels"):
            self._gpu_temp_labels = {}

        if selected_components.get("gpu"):
            devices = selected_components.get("gpu_info", hardware_info.get("gpu_info", []))
            for display_index, gpu in enumerate(devices):
                vendor = str(gpu.get("vendor", "")).lower()
                gpu_index = gpu.get("index", display_index)
                key = gpu_key(vendor, gpu_index)
                load_label, vram_label, temp_label = gpu_indicator_labels(
                    vendor, gpu_index, display_index
                )
                if gpu.get("memory_kind") == "shared":
                    vram_label = f"Shr{display_index}"
                self._gpu_temp_labels[key] = temp_label
                specs.extend((
                    ("gpus", key, "load", load_label),
                    ("gpus", key, "vram", vram_label),
                ))

        if selected_components.get("network"):
            for index, adapter in enumerate(hardware_info.get("network_adapters", []), 1):
                specs.append(("network", adapter, "send", f"U{index}"))
                specs.append(("network", adapter, "recv", f"D{index}"))

        # Do not reuse the tray's registration order here.  Overlay tiles are
        # placed directly in a Tk grid and must always follow drive-letter order.
        for device, partition in sort_drive_selections(
            selected_components.get("drives", [])
        ):
            specs.append(("drives", f"{device}|{partition}", "io", partition))

        if not specs:
            tk.Label(
                self.body, text="No monitoring components selected.",
                bg=_BG, fg=_MUTED, font=("Segoe UI", 8),
            ).grid(row=0, column=0, padx=3, pady=3)
            return

        for category, key, field, label in specs:
            tile = IndicatorTile(self.body, label, drive=(category == "drives"))
            metric_key = (category, key, field)
            self._tiles[metric_key] = tile
            self._tile_order.append(metric_key)

        # Start wide enough to remain compact vertically; users can change the
        # number of columns with the bottom-right grip or the context menu.
        self._columns = min(8, len(self._tile_order))
        self._arrange_tiles(self._columns, resize_window=False)

    def _arrange_tiles(self, columns: int, resize_window: bool = True) -> None:
        """Reflow fixed 50px tiles and shrink the window to the required grid."""
        if not self._tile_order:
            return
        self._columns = max(1, min(int(columns), len(self._tile_order)))
        self._sync_header_title_visibility()
        for index, key in enumerate(self._tile_order):
            tile = self._tiles[key]
            tile.canvas.grid_configure(
                row=index // self._columns,
                column=index % self._columns,
                padx=2,
                pady=2,
                sticky="nsew",
            )
        self.window.update_idletasks()
        if resize_window:
            x, y = self.window.winfo_x(), self.window.winfo_y()
            width = self.window.winfo_reqwidth()
            height = self.window.winfo_reqheight()
            self.window.geometry(f"{width}x{height}{self._position_spec(x, y)}")

    def _sync_header_title_visibility(self) -> None:
        """Hide the app name in single-column mode so it cannot widen the overlay."""
        title = getattr(self, "title_label", None)
        collapse_button = getattr(self, "collapse_button", None)
        if title is None or collapse_button is None:
            return

        visible = title.winfo_manager() == "pack"
        should_show = self._columns > 1
        if should_show and not visible:
            title.pack(
                side="left", fill="x", expand=True, before=collapse_button
            )
        elif not should_show and visible:
            title.pack_forget()

    def _apply_initial_position(self, position: dict[str, int] | None) -> None:
        columns = None
        if isinstance(position, dict):
            saved_columns = position.get("columns")
            if isinstance(saved_columns, int) and not isinstance(saved_columns, bool):
                columns = saved_columns
        if columns and self._tile_order:
            self._arrange_tiles(columns, resize_window=False)

        self.window.update_idletasks()
        if (isinstance(position, dict)
                and isinstance(position.get("x"), int)
                and isinstance(position.get("y"), int)):
            x, y = position["x"], position["y"]
        else:
            x = max(0, (self.window.winfo_screenwidth() - self.window.winfo_reqwidth()) // 2)
            y = 28
        width = self.window.winfo_reqwidth()
        height = self.window.winfo_reqheight()
        self.window.geometry(f"{width}x{height}{self._position_spec(x, y)}")

    @staticmethod
    def _position_spec(x: int, y: int) -> str:
        """Format signed offsets correctly for multi-monitor desktops."""
        return f"{int(x):+d}{int(y):+d}"

    @staticmethod
    def columns_for_resize(start_columns: int, delta_x: int, tile_count: int) -> int:
        """Snap horizontal dragging to whole tile columns."""
        requested = start_columns + int(round(delta_x / TILE_PITCH))
        return max(1, min(max(1, tile_count), requested))

    @staticmethod
    def grid_dimensions(tile_count: int, columns: int) -> tuple[int, int]:
        """Return the number of grid columns and rows for a tile count."""
        if tile_count <= 0:
            return 0, 0
        columns = max(1, min(int(columns), int(tile_count)))
        rows = (int(tile_count) + columns - 1) // columns
        return columns, rows

    def _bind_drag_area(self, widget: tk.Widget) -> None:
        """Bind drag start to passive widgets, excluding controls and resize grip."""
        if widget is self.resize_grip:
            return

        try:
            widget_class = widget.winfo_class()
        except tk.TclError:
            return

        interactive_classes = {
            "Button", "TButton", "Checkbutton", "TCheckbutton",
            "Radiobutton", "TRadiobutton", "Entry", "TEntry", "Text",
            "Spinbox", "TSpinbox", "Scale", "TScale", "Scrollbar",
            "TScrollbar", "Listbox", "Menubutton", "TMenubutton",
        }
        if widget_class in interactive_classes:
            return

        widget.bind("<ButtonPress-1>", self._start_drag, add="+")
        for child in widget.winfo_children():
            self._bind_drag_area(child)

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_offset = (
            event.x_root - self.window.winfo_x(),
            event.y_root - self.window.winfo_y(),
        )
        self._drag_moved = False

        # Dismiss a tile tooltip before moving the window beneath the pointer.
        for tile in self._tiles.values():
            if tile.canvas is event.widget:
                tile._hide_tooltip()
                break

    def _drag(self, event: tk.Event) -> None:
        if self._drag_offset is None:
            return
        x = event.x_root - self._drag_offset[0]
        y = event.y_root - self._drag_offset[1]
        if x != self.window.winfo_x() or y != self.window.winfo_y():
            self._drag_moved = True
            self.window.geometry(self._position_spec(x, y))

    def _end_drag(self, _event: tk.Event) -> None:
        moved = self._drag_moved
        self._drag_offset = None
        self._drag_moved = False
        if moved:
            self._schedule_position_save()

    def _start_resize(self, event: tk.Event) -> None:
        self._resize_origin = (event.x_root, self._columns)

    def _resize(self, event: tk.Event) -> None:
        if self._resize_origin is None or not self._tile_order:
            return
        start_x, start_columns = self._resize_origin
        new_columns = self.columns_for_resize(
            start_columns, event.x_root - start_x, len(self._tile_order)
        )
        if new_columns != self._columns:
            self._arrange_tiles(new_columns, resize_window=True)

    def _end_resize(self, _event: tk.Event) -> None:
        self._resize_origin = None
        self._schedule_position_save()

    def _more_columns(self) -> None:
        if self._tile_order:
            self._arrange_tiles(self._columns + 1)
            self._schedule_position_save()

    def _fewer_columns(self) -> None:
        if self._tile_order:
            self._arrange_tiles(self._columns - 1)
            self._schedule_position_save()

    def _schedule_position_save(self) -> None:
        if self._position_after_id:
            try:
                self.window.after_cancel(self._position_after_id)
            except tk.TclError:
                pass
        self._position_after_id = self.window.after(200, self._save_position)

    def _save_position(self) -> None:
        self._position_after_id = None
        if not self._closed and not self._collapsed:
            self.on_position_change(self.get_position())

    def get_position(self) -> dict[str, int]:
        """Return overlay location and chosen tile-column layout."""
        return {
            "x": int(self.window.winfo_x()),
            "y": int(self.window.winfo_y()),
            "columns": int(self._columns),
        }

    def _bind_context_menu(self, widget: tk.Widget) -> None:
        widget.bind("<Button-3>", self._show_context_menu)
        for child in widget.winfo_children():
            self._bind_context_menu(child)

    def _show_context_menu(self, event: tk.Event) -> None:
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()

    def toggle_collapsed(self) -> None:
        if self._closed:
            return
        x, y = self.window.winfo_x(), self.window.winfo_y()
        if self._collapsed:
            self.body.pack(fill="both", expand=False)
            self.resize_footer.pack(fill="x")
            self.title_label.configure(text="SMART MONITOR")
            self.collapse_button.configure(text="–")
            self._collapsed = False
            self.window.update_idletasks()
            self.window.geometry(
                f"{self.window.winfo_reqwidth()}x{self.window.winfo_reqheight()}"
                f"{self._position_spec(x, y)}"
            )
            self._schedule_position_save()
        else:
            self.body.pack_forget()
            self.resize_footer.pack_forget()
            self.title_label.configure(text="SM")
            self.collapse_button.configure(text="+")
            self._collapsed = True
            self.window.update_idletasks()
            self.window.geometry(
                f"{self.window.winfo_reqwidth()}x{self.window.winfo_reqheight()}"
                f"{self._position_spec(x, y)}"
            )

    def _request_exit(self) -> None:
        if not self._closed:
            self.on_exit()

    def refresh(self) -> None:
        """Render only when the unified poller publishes a new metric cycle."""
        if self._closed:
            return

        data, generation, _sampled_at = self.metrics.versioned_snapshot()
        if generation != self._last_metrics_generation:
            self._last_metrics_generation = generation
            self._render_snapshot(data)

        # This is a UI-only check; it never calls a hardware/backend API.
        # It picks up the newly published two-second snapshot promptly.
        self._refresh_after_id = self.window.after(100, self.refresh)

    def _sync_gpu_temperature_tiles(self, data: dict[str, Any]) -> None:
        """Create temperature tiles only for GPUs with a valid sensor reading."""
        gpu_metrics = data.get("gpus", {})
        changed = False
        for gpu_key_value, label in self._gpu_temp_labels.items():
            tile_key = ("gpus", gpu_key_value, "temp")
            metric = gpu_metrics.get(gpu_key_value) or {}
            available = gpu_temperature_available(metric.get("temperature_c"))
            tile = self._tiles.get(tile_key)

            if available and tile is None:
                tile = IndicatorTile(self.body, label)
                self._tiles[tile_key] = tile
                # Keep the order load, memory, temperature for each GPU.
                memory_key = ("gpus", gpu_key_value, "vram")
                try:
                    insert_at = self._tile_order.index(memory_key) + 1
                except ValueError:
                    insert_at = len(self._tile_order)
                self._tile_order.insert(insert_at, tile_key)
                changed = True
            elif not available and tile is not None:
                tile._hide_tooltip()
                try:
                    tile.canvas.destroy()
                except tk.TclError:
                    pass
                self._tiles.pop(tile_key, None)
                try:
                    self._tile_order.remove(tile_key)
                except ValueError:
                    pass
                changed = True

        if changed and self._tile_order:
            self._arrange_tiles(self._columns, resize_window=True)

    def _render_snapshot(self, data: dict[str, Any]) -> None:
        """Render every indicator from the same atomic metric snapshot."""
        self._sync_gpu_temperature_tiles(data)
        cpu = data.get("cpu")
        tile = self._tiles.get(("cpu", "cpu", "percent"))
        if tile:
            percent = cpu.get("percent") if cpu else None
            tile.draw(f"{percent:.0f}%" if percent is not None else "--", percent)
            tile.set_tooltip(cpu_metric_tooltip(cpu))

        ram = data.get("ram")
        tile = self._tiles.get(("ram", "ram", "percent"))
        if tile:
            percent = ram.get("percent") if ram else None
            tile.draw(f"{percent:.0f}%" if percent is not None else "--", percent)

        for (category, key, field), tile in self._tiles.items():
            if category == "gpus":
                metric = data.get("gpus", {}).get(key)
                if not metric:
                    tile.set_tooltip(f"{key}\nGPU metric unavailable")
                    tile.draw("--", None)
                    continue
                tile.set_tooltip(gpu_metric_tooltip(metric, field))
                if field == "load":
                    percent = metric.get("utilization_percent")
                    tile.draw(f"{percent:.0f}%" if percent is not None else "--", percent)
                elif field == "vram":
                    used = metric.get("memory_used_mb")
                    total = metric.get("memory_total_mb")
                    if used is not None and total is not None and total > 0:
                        percent = used / total * 100.0
                        detail = f"{used:.0f}/{total:.0f}"
                        if len(detail) > 9:
                            detail = f"{used / 1024:.1f}/{total / 1024:.1f}G"
                        tile.draw(f"{percent:.0f}%", percent, detail)
                    else:
                        tile.draw("--", None)
                elif field == "temp":
                    temperature = metric.get("temperature_c")
                    if gpu_temperature_available(temperature):
                        limit = metric.get("temperature_limit_c") or 100.0
                        percent = (
                            (max(30.0, min(float(temperature), float(limit))) - 30.0)
                            / (float(limit) - 30.0) * 100.0
                        ) if limit > 30 else 0.0
                        tile.draw(f"{temperature:.0f}°", percent, "TEMP")
                    else:
                        tile.draw("--", None)

            elif category == "network":
                metric = data.get("network", {}).get(key)
                if not metric:
                    tile.draw("--", None)
                    continue
                metric_key = "send_kb_s" if field == "send" else "recv_kb_s"
                speed = max(0.0, float(metric.get(metric_key) or 0.0))
                percent = min(100.0, speed / (100.0 * 1024.0) * 100.0)
                value, unit = self._format_speed(speed)
                tile.draw(value, percent, unit)

            elif category == "drives":
                metric = data.get("drives", {}).get(key)
                if not metric:
                    tile.draw_drive(tile.label, 0.0, 0.0)
                    continue
                read_speed = max(0.0, float(metric.get("read_mb_s") or 0.0))
                write_speed = max(0.0, float(metric.get("write_mb_s") or 0.0))
                tile.draw_drive(tile.label, read_speed, write_speed)

    @staticmethod
    def _format_speed(value_kb: float) -> tuple[str, str]:
        """Return a compact number and unit that fit a 50px indicator tile."""
        value = max(0.0, float(value_kb))
        if value >= 1024 * 1024:
            return f"{value / (1024 * 1024):.1f}", "GB/s"
        if value >= 1024:
            return f"{value / 1024:.1f}", "MB/s"
        return f"{value:.0f}", "KB/s"

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        for tile in self._tiles.values():
            tile._hide_tooltip()
        for after_id in (self._position_after_id, self._refresh_after_id):
            if after_id:
                try:
                    self.window.after_cancel(after_id)
                except tk.TclError:
                    pass
        try:
            self.window.destroy()
        except tk.TclError:
            pass
