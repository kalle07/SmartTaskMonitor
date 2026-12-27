"""Tkinter hardware selection window."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk


class ScrollableFrame(ttk.Frame):
    """A compact vertical scroll area used only when the device list is long."""

    def __init__(self, master: tk.Misc, **kwargs) -> None:
        super().__init__(master, **kwargs)
        self.canvas = tk.Canvas(
            self,
            highlightthickness=0,
            borderwidth=0,
            takefocus=True,
        )
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.content = ttk.Frame(self.canvas)
        self._window_id = self.canvas.create_window(
            (0, 0), window=self.content, anchor="nw"
        )

        self.canvas.pack(side="left", fill="both", expand=True)
        self.content.bind("<Configure>", self._update_scroll_region)
        self.canvas.bind("<Configure>", self._resize_content)
        self._wheel_bindings: list[tuple[tk.Misc, str]] = []

    def _update_scroll_region(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _resize_content(self, event) -> None:
        self.canvas.itemconfigure(self._window_id, width=event.width)

    def _on_mousewheel(self, event) -> None:
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def bind_mousewheel(self) -> None:
        """Bind wheel scrolling to this area without installing global hooks."""
        def bind_tree(widget: tk.Misc) -> None:
            binding_id = widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
            if binding_id:
                self._wheel_bindings.append((widget, binding_id))
            for child in widget.winfo_children():
                bind_tree(child)

        bind_tree(self.canvas)
        bind_tree(self.content)

    def set_viewport(self, width: int, height: int, scroll: bool) -> None:
        """Set the visible area and show a scrollbar only when it is needed."""
        self.canvas.configure(width=max(1, width), height=max(1, height))
        if scroll:
            if not self.scrollbar.winfo_manager():
                self.scrollbar.pack(side="right", fill="y")
        elif self.scrollbar.winfo_manager():
            self.scrollbar.pack_forget()

    def unbind_mousewheel(self) -> None:
        """Remove the local wheel bindings before the dialog is hidden."""
        for widget, binding_id in self._wheel_bindings:
            try:
                widget.unbind("<MouseWheel>", binding_id)
            except tk.TclError:
                pass
        self._wheel_bindings.clear()


class MainFrame(tk.Tk):
    """Compact startup selection dialog that sizes itself to its content."""

    MAX_WIDTH = 500
    MAX_HEIGHT = 800
    MIN_WIDTH = 300
    MIN_HEIGHT = 200
    INITIAL_WIDTH = round(620 * 0.8)
    INITIAL_VERTICAL_SHIFT = 0.05
    OUTER_PADDING = 12
    SECTION_GAP = 8
    MAX_CONTENT_HEIGHT = 620

    def __init__(
        self,
        *args,
        hardware_info=None,
        result_queue=None,
        saved_config=None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.hardware_info = hardware_info or {}
        self.result_queue = result_queue
        self.saved_config = saved_config if isinstance(saved_config, dict) else {}
        self._submitted = False
        self.countdown_timer = 10
        self.variables: dict[str, tk.BooleanVar] = {}
        self.item_variables: dict[str, dict[str, tk.BooleanVar]] = {
            "gpu_items": {},
            "network_items": {},
        }
        self.drive_variables: list[tuple[str, str, tk.BooleanVar]] = []

        self.title("SmartTaskTool by Sevenof9")
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.minsize(self.MIN_WIDTH, self.MIN_HEIGHT)
        self.resizable(False, False)

        self._build_layout()
        self._fit_window_to_content()
        self.submit_button.focus_set()
        self.after(1000, self.update_countdown)

    def _build_layout(self) -> None:
        """Build a grouped layout with a fixed footer and compact device list."""
        container = ttk.Frame(self, padding=self.OUTER_PADDING)
        container.pack(fill="both", expand=True)

        header = ttk.Frame(container)
        self._header = header
        header.pack(fill="x", pady=(0, self.SECTION_GAP))
        ttk.Label(
            header,
            text="Choose what to monitor",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            header,
            text="Polling: 2 s  •  Drive threshold: 2 MB/s",
        ).pack(anchor="w", pady=(2, 0))

        display_frame = ttk.LabelFrame(
            container, text="Indicator display", padding=(8, 6)
        )
        self._display_frame = display_frame
        display_frame.pack(fill="x", pady=(0, self.SECTION_GAP))

        self.display_mode_var = tk.StringVar(
            master=self,
            value=(
                self.saved_config.get("display_mode", "tray")
                if self.saved_config.get("display_mode") in {"tray", "overlay"}
                else "tray"
            ),
        )
        mode_row = ttk.Frame(display_frame)
        mode_row.pack(fill="x")
        ttk.Radiobutton(
            mode_row,
            text="System tray",
            value="tray",
            variable=self.display_mode_var,
        ).pack(side="left", padx=(0, 18))
        ttk.Radiobutton(
            mode_row,
            text="Floating overlay",
            value="overlay",
            variable=self.display_mode_var,
        ).pack(side="left")

        transparency_row = ttk.Frame(display_frame)
        transparency_row.pack(fill="x", pady=(6, 0))
        ttk.Label(transparency_row, text="Overlay transparency").pack(side="left")
        self.overlay_transparency_var = tk.DoubleVar(
            master=self, value=self._saved_transparency()
        )
        self.transparency_scale = ttk.Scale(
            transparency_row,
            from_=0,
            to=90,
            variable=self.overlay_transparency_var,
            command=self._update_transparency_label,
        )
        self.transparency_scale.pack(side="left", fill="x", expand=True, padx=10)
        self.transparency_value_label = ttk.Label(
            transparency_row,
            text=f"{self._selected_transparency()}%",
            width=5,
            anchor="e",
        )
        self.transparency_value_label.pack(side="right")
        self.display_mode_var.trace_add("write", self._update_overlay_controls)
        self._update_overlay_controls()

        selection_frame = ttk.LabelFrame(
            container, text="Hardware components", padding=(8, 8)
        )
        self._selection_frame = selection_frame
        selection_frame.pack(fill="both", expand=True)
        self.scroll_area = ScrollableFrame(selection_frame)
        self.scroll_area.pack(fill="both", expand=True)
        self._build_component_groups(self.scroll_area.content)
        self.scroll_area.bind_mousewheel()

        footer = ttk.Frame(container)
        self._footer = footer
        footer.pack(fill="x", pady=(self.SECTION_GAP, 0))
        self.countdown_label = ttk.Label(
            footer, text="Auto-start in 10 seconds", anchor="w"
        )
        self.countdown_label.pack(side="left")

        actions = ttk.Frame(footer)
        actions.pack(side="right")
        self.exit_button = ttk.Button(
            actions, text="Exit", command=self.on_close
        )
        self.exit_button.pack(side="right", padx=(8, 0))
        self.submit_button = ttk.Button(
            actions,
            text="Start monitoring (10)",
            command=self.submit_values,
        )
        self.submit_button.pack(side="right")

    def _build_component_groups(self, parent: ttk.Frame) -> None:
        """Arrange system, GPU, network, and storage options in two columns."""
        parent.grid_columnconfigure(0, weight=1, uniform="hardware")
        parent.grid_columnconfigure(1, weight=1, uniform="hardware")

        system_frame = ttk.LabelFrame(parent, text="System", padding=(7, 5))
        system_frame.grid(
            row=0, column=0, sticky="nsew", padx=(0, 5), pady=(0, 7)
        )
        self._add_component(
            system_frame, "cpu", self._cpu_label(),
            value=self._saved_component("cpu"),
        )
        self._add_component(
            system_frame, "ram", self._ram_label(),
            value=self._saved_component("ram"),
        )

        graphics_frame = ttk.LabelFrame(parent, text="Graphics", padding=(7, 5))
        graphics_frame.grid(
            row=0, column=1, sticky="nsew", padx=(5, 0), pady=(0, 7)
        )
        gpu_info = self.hardware_info.get("gpu_info", [])
        if gpu_info:
            for index, gpu in enumerate(gpu_info):
                total = gpu.get("memory_total_bytes")
                total_mb = round(total / 1024**2) if total is not None else "N/A"
                backend = gpu.get("backend", "unknown")
                memory_label = {"shared": "shared", "unknown": "memory"}.get(
                    gpu.get("memory_kind"), "VRAM"
                )
                label = (
                    f"{gpu.get('name', 'Unknown GPU')} "
                    f"({total_mb} MB {memory_label} / {backend})"
                )
                item_key = str(
                    gpu.get("id")
                    or f"{gpu.get('vendor', 'gpu')}-{gpu.get('index', index)}"
                )
                self._add_component(
                    graphics_frame,
                    "gpu",
                    label,
                    unique=True,
                    item_key=item_key,
                    value=self._saved_gpu(
                        item_key, gpu.get("vendor", "gpu"), gpu.get("index", index)
                    ),
                )
        else:
            ttk.Label(
                graphics_frame, text="No GPU data available", wraplength=190
            ).pack(anchor="w")

        row = 1
        adapters = self.hardware_info.get("network_adapters", [])
        if adapters:
            network_frame = ttk.LabelFrame(
                parent, text="Network adapters", padding=(7, 5)
            )
            network_frame.grid(
                row=row, column=0, sticky="nsew", padx=(0, 5), pady=(0, 7)
            )
            for adapter in adapters:
                self._add_component(
                    network_frame,
                    "network",
                    adapter,
                    unique=True,
                    item_key=adapter,
                    value=self._saved_item("network_items", adapter),
                )

        if self.hardware_info.get("drive_map"):
            storage_frame = ttk.LabelFrame(
                parent, text="Storage", padding=(7, 5)
            )
            storage_frame.grid(
                row=row, column=1, sticky="nsew", padx=(5, 0), pady=(0, 7)
            )
            self._add_drives(storage_frame)

    def _fit_window_to_content(self) -> None:
        """Set the initial height to the actual content, not an arbitrary size."""
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        width = min(
            self.INITIAL_WIDTH,
            self.MAX_WIDTH,
            max(self.MIN_WIDTH, screen_width - 40),
        )
        outer_width = width - 2 * self.OUTER_PADDING
        inner_width = max(120, outer_width - 36)

        # First measure at the intended width so long device names wrap instead
        # of forcing the entire dialog wider than its designed footprint.
        self.scroll_area.set_viewport(inner_width, 1, scroll=False)
        self.update_idletasks()
        content_height = self.scroll_area.content.winfo_reqheight()

        fixed_height = (
            2 * self.OUTER_PADDING
            + self._header.winfo_reqheight()
            + self.SECTION_GAP
            + self._display_frame.winfo_reqheight()
            + self.SECTION_GAP
            + self._selection_frame_chrome()
            + self._footer.winfo_reqheight()
            + self.SECTION_GAP
        )
        available_height = min(
            self.MAX_HEIGHT,
            max(self.MIN_HEIGHT, screen_height - 80),
        )
        max_viewport = max(80, min(self.MAX_CONTENT_HEIGHT, available_height - fixed_height))
        viewport_height = min(content_height, max_viewport)

        # If scrolling is required, reserve the scrollbar width and remeasure;
        # the narrower columns can make labels wrap onto additional lines.
        needs_scroll = content_height > viewport_height
        if needs_scroll:
            scrollbar_width = self.scroll_area.scrollbar.winfo_reqwidth()
            inner_width = max(120, inner_width - scrollbar_width)
            self.scroll_area.set_viewport(inner_width, viewport_height, scroll=True)
            self.update_idletasks()
            content_height = self.scroll_area.content.winfo_reqheight()
            viewport_height = min(content_height, max_viewport)
        else:
            self.scroll_area.set_viewport(inner_width, max(1, viewport_height), scroll=False)

        height = min(available_height, fixed_height + viewport_height)
        self.geometry(self._initial_geometry(screen_width, screen_height, width, height))

    def _selection_frame_chrome(self) -> int:
        """Return the label-frame's height excluding its scrollable child."""
        requested = self._selection_frame.winfo_reqheight()
        child = self.scroll_area.winfo_reqheight()
        return max(0, requested - child)

    @classmethod
    def _initial_geometry(
        cls,
        screen_width: int,
        screen_height: int,
        width: int | None = None,
        height: int | None = None,
    ) -> str:
        """Center a content-sized window and shift it 5% upward."""
        width = min(width or cls.INITIAL_WIDTH, cls.MAX_WIDTH, screen_width - 40)
        height = min(height or cls.MIN_HEIGHT, cls.MAX_HEIGHT, screen_height - 80)
        width = max(cls.MIN_WIDTH, width)
        height = max(cls.MIN_HEIGHT, height)
        x = max(0, (screen_width - width) // 2)
        y = max(
            0,
            (screen_height - height) // 2
            - round(screen_height * cls.INITIAL_VERTICAL_SHIFT),
        )
        return f"{width}x{height}+{x}+{y}"

    def _cpu_label(self) -> str | None:
        info = self.hardware_info.get("cpu_info")
        if not info:
            return None
        return (
            f"CPU: {info.get('logical_cores')} logical / "
            f"{info.get('physical_cores')} physical cores; "
            f"{info.get('frequency', 'N/A')} MHz"
        )

    def _ram_label(self) -> str | None:
        info = self.hardware_info.get("ram_info")
        if not info:
            return None
        return (
            f"RAM: {info.get('total_gb', 'N/A')} GB total / "
            f"{info.get('available_gb', 'N/A')} GB available"
        )

    def _display_mode(self) -> str:
        # __dict__ access keeps object.__new__ lifecycle tests safe: Tkinter's
        # __getattr__ otherwise tries to query Tcl for missing attributes.
        attributes = self.__dict__
        variable = attributes.get("display_mode_var")
        saved_config = attributes.get("saved_config", {})
        value = variable.get() if variable else saved_config.get("display_mode", "tray")
        return value if value in {"tray", "overlay"} else "tray"

    def _saved_transparency(self) -> int:
        saved_config = self.__dict__.get("saved_config", {})
        value = saved_config.get("overlay_transparency_percent", 30)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 30
        return max(0, min(90, int(round(value))))

    def _selected_transparency(self) -> int:
        variable = self.__dict__.get("overlay_transparency_var")
        value = variable.get() if variable is not None else self._saved_transparency()
        try:
            return max(0, min(90, int(round(float(value)))))
        except (TypeError, ValueError):
            return 30

    def _update_transparency_label(self, _value=None) -> None:
        label = self.__dict__.get("transparency_value_label")
        if label is not None:
            label.configure(text=f"{self._selected_transparency()}%")

    def _update_overlay_controls(self, *_args) -> None:
        scale = self.__dict__.get("transparency_scale")
        if scale is None:
            return
        if self._display_mode() == "overlay":
            scale.state(["!disabled"])
        else:
            scale.state(["disabled"])

    def _saved_component(self, category: str) -> bool:
        components = self.saved_config.get("components", {})
        value = components.get(category, True) if isinstance(components, dict) else True
        return value if isinstance(value, bool) else True

    def _saved_item(self, section: str, item_key: str) -> bool:
        items = self.saved_config.get(section, {})
        value = items.get(item_key, True) if isinstance(items, dict) else True
        return value if isinstance(value, bool) else True

    def _saved_gpu(self, item_key: str, vendor: str, index: int) -> bool:
        """Use legacy vendor/index preferences only until stable IDs exist."""
        items = self.saved_config.get("gpu_items", {})
        if item_key not in items and not any(
            key.startswith(f"{vendor}-") and not key[len(vendor) + 1:].isdecimal()
            for key in items
        ):
            item_key = f"{vendor}-{index}"
        return self._saved_item("gpu_items", item_key)

    def _add_checkbox(
        self, parent, label: str, variable: tk.BooleanVar
    ) -> None:
        """Place a native ttk checkbox beside a label that can wrap cleanly."""
        row = ttk.Frame(parent)
        row.pack(anchor="w", fill="x", pady=2)
        ttk.Checkbutton(row, variable=variable).pack(side="left", anchor="n")
        text_label = ttk.Label(
            row, text=label, wraplength=195, justify="left", cursor="hand2"
        )
        text_label.pack(side="left", fill="x", expand=True, padx=(4, 0))
        text_label.bind(
            "<Button-1>",
            lambda _event, item=variable: item.set(not item.get()),
        )

    def _add_component(
        self,
        parent,
        category: str,
        label: str | None,
        unique: bool = False,
        item_key: str | None = None,
        value: bool = True,
    ) -> None:
        if not label:
            return
        variable = tk.BooleanVar(master=self, value=bool(value))
        self._add_checkbox(parent, label, variable)
        if unique:
            self.variables[f"{category}_{len(self.variables)}"] = variable
            self.item_variables[f"{category}_items"][item_key or label] = variable
        else:
            self.variables[category] = variable

    def _add_drives(self, parent) -> None:
        drive_map = self.hardware_info.get("drive_map", {})
        for device in sorted(drive_map):
            for partition in sorted(
                drive_map[device], key=lambda item: item.get("letter", "")
            ):
                letter = partition.get("letter", "N/A")
                label = partition.get("label", "N/A")
                saved_drives = self.saved_config.get("drives", {})
                saved_device = (
                    saved_drives.get(device, {})
                    if isinstance(saved_drives, dict)
                    else {}
                )
                saved_value = (
                    saved_device.get(letter, True)
                    if isinstance(saved_device, dict)
                    else True
                )
                variable = tk.BooleanVar(master=self, value=bool(saved_value))
                self._add_checkbox(
                    parent, f"{device} · {letter} ({label})", variable
                )
                self.drive_variables.append((device, letter, variable))

    def update_countdown(self) -> None:
        if self._submitted:
            return
        self.countdown_timer -= 1
        if self.countdown_timer <= 0:
            self.submit_values()
            return
        self.submit_button.configure(
            text=f"Start monitoring ({self.countdown_timer})"
        )
        self.countdown_label.configure(
            text=f"Auto-start in {self.countdown_timer} seconds"
        )
        self.after(1000, self.update_countdown)

    def _selection(self, closed: bool = False) -> dict:
        if closed:
            selected = {
                "cpu": False,
                "ram": False,
                "gpu": False,
                "network": False,
                "drives": [],
            }
        else:
            selected = {
                "cpu": bool(self.variables.get("cpu") and self.variables["cpu"].get()),
                "ram": bool(self.variables.get("ram") and self.variables["ram"].get()),
                "gpu": any(
                    var.get()
                    for key, var in self.variables.items()
                    if key.startswith("gpu_")
                )
                or bool(self.variables.get("gpu") and self.variables["gpu"].get()),
                "network": any(
                    var.get()
                    for key, var in self.variables.items()
                    if key.startswith("network_")
                )
                or bool(
                    self.variables.get("network")
                    and self.variables["network"].get()
                ),
                "drives": [
                    (device, letter)
                    for device, letter, var in self.drive_variables
                    if var.get()
                ],
            }
        selected.update(
            {
                "cpu_info": self.hardware_info.get("cpu_info", {}),
                "ram_info": self.hardware_info.get("ram_info", {}),
                "gpu_info": [
                    gpu for gpu in self.hardware_info.get("gpu_info", [])
                    if not closed
                    and gpu.get("id") in self.item_variables["gpu_items"]
                    and self.item_variables["gpu_items"][gpu["id"]].get()
                ],
                "network_adapters": self.hardware_info.get("network_adapters", []),
                "drive_map": self.hardware_info.get("drive_map", {}),
            }
        )
        return selected

    def _settings_snapshot(self) -> dict:
        """Capture every visible checkbox, including individual GPUs/adapters/drives."""
        components = {
            key: bool(self.variables[key].get())
            for key in ("cpu", "ram")
            if key in self.variables
        }
        drives: dict[str, dict[str, bool]] = {}
        for device, letter, variable in self.drive_variables:
            drives.setdefault(device, {})[letter] = bool(variable.get())
        saved_config = self.__dict__.get("saved_config", {})
        return {
            "display_mode": self._display_mode(),
            "overlay_position": saved_config.get("overlay_position"),
            "overlay_transparency_percent": self._selected_transparency(),
            "components": components,
            "gpu_items": {
                key: bool(variable.get())
                for key, variable in self.item_variables["gpu_items"].items()
            },
            "network_items": {
                key: bool(variable.get())
                for key, variable in self.item_variables["network_items"].items()
            },
            "drives": drives,
        }

    def _finish(self, selection: dict, persist_config: bool = True) -> None:
        """Publish the selection and hide the window without destroying Tcl/Tk."""
        if self._submitted:
            return
        self._submitted = True
        scroll_area = self.__dict__.get("scroll_area")
        if scroll_area is not None:
            scroll_area.unbind_mousewheel()
        selection["_display_mode"] = self._display_mode()
        selection["_persist_config"] = persist_config
        if persist_config:
            selection["_settings_snapshot"] = self._settings_snapshot()
        if self.result_queue:
            self.result_queue.put(selection)
        self.withdraw()

    def destroy(self) -> None:
        """Destroy Tk on the owning thread, releasing Tcl variables first."""
        if getattr(self, "_destroying", False):
            return
        self._destroying = True

        getattr(self, "variables", {}).clear()
        for variables in getattr(self, "item_variables", {}).values():
            variables.clear()
        getattr(self, "item_variables", {}).clear()
        getattr(self, "drive_variables", []).clear()
        super().destroy()

    def submit_values(self) -> None:
        if self._submitted:
            return
        self._finish(self._selection())

    def on_close(self) -> None:
        if self._submitted:
            return
        self._finish(self._selection(closed=True), persist_config=False)


if __name__ == "__main__":
    import queue

    sample = {
        "cpu_info": {"logical_cores": 8, "physical_cores": 4, "frequency": 3200},
        "ram_info": {"total_gb": 16, "available_gb": 10},
        "gpu_info": [],
        "network_adapters": ["Ethernet", "Wi-Fi"],
        "drive_map": {"Disk0": [{"letter": "C:", "label": "System"}]},
    }
    MainFrame(hardware_info=sample, result_queue=queue.Queue()).mainloop()
