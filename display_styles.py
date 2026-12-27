"""Shared visual rules for tray and overlay indicators."""
from __future__ import annotations

import math

DRIVE_COLOR_RGB: dict[str, tuple[int, int, int]] = {
    "gray": (160, 160, 160),
    "green": (0, 128, 0),
    "red": (128, 0, 0),
    "yellow": (220, 220, 0),
}
DRIVE_ACTIVITY_THRESHOLD_MB_S = 2.0


def gpu_key(vendor: str, index: int) -> str:
    """Keep the same per-vendor identity in the tray and overlay."""
    prefix = {"nvidia": "N", "amd": "A", "intel": "I"}.get(vendor.lower(), "G")
    return f"{prefix}{index}"


def gpu_temperature_available(value: object) -> bool:
    """Return True only for a plausible, non-zero GPU temperature reading."""
    try:
        temperature = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(temperature) and 0.0 < temperature <= 150.0


def get_drive_activity_color(read_mb_s: float, write_mb_s: float) -> str:
    """Return the same drive activity color used by the system-tray icons."""
    read_speed = max(0.0, float(read_mb_s))
    write_speed = max(0.0, float(write_mb_s))
    threshold = DRIVE_ACTIVITY_THRESHOLD_MB_S

    if read_speed < threshold and write_speed < threshold:
        return "gray"
    if read_speed >= threshold and write_speed >= threshold:
        ratio = read_speed / write_speed if write_speed else float("inf")
        if 1 / 5 <= ratio <= 5:
            return "yellow"
        return "red" if write_speed > read_speed else "green"
    if write_speed >= threshold:
        return "red"
    if read_speed >= threshold:
        return "green"
    return "gray"


def drive_color_hex(color_name: str) -> str:
    """Return a Tk-compatible hex color for a drive activity state."""
    rgb = DRIVE_COLOR_RGB.get(color_name, DRIVE_COLOR_RGB["gray"])
    return "#%02x%02x%02x" % rgb


def drive_text_color(color_name: str) -> str:
    """Choose legible text color using the tray icon's brightness rule."""
    rgb = DRIVE_COLOR_RGB.get(color_name, DRIVE_COLOR_RGB["gray"])
    return "#000000" if sum(rgb) / 3 > 130 else "#ffffff"
