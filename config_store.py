"""Persistent GUI selection settings for SmartTaskMonitor."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

CONFIG_FILENAME = "SmartTaskMonitor_config.json"
CONFIG_VERSION = 1
DEFAULT_OVERLAY_TRANSPARENCY_PERCENT = 30
MAX_OVERLAY_TRANSPARENCY_PERCENT = 90


def get_config_path() -> Path:
    """Return the settings path beside the executable (or source entry point)."""
    if getattr(sys, "frozen", False):
        base_directory = Path(sys.executable).resolve().parent
    else:
        base_directory = Path(__file__).resolve().parent
    return base_directory / CONFIG_FILENAME


def load_config(path: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    """Load settings, returning None when missing or unusable.

    The GUI interprets missing keys as selected, so a missing/corrupt config
    naturally starts with every available checkbox enabled.
    """
    config_path = Path(path) if path is not None else get_config_path()
    try:
        with config_path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        print(f"[INFO] No selection config found; all options will be selected: {config_path}")
        return None
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[WARN] Could not read selection config; using all-selected defaults: {exc}")
        return None

    if not isinstance(data, dict) or data.get("version") != CONFIG_VERSION:
        print("[WARN] Selection config has an unsupported format; using all-selected defaults.")
        return None

    # Keep only recognized mapping sections with string keys and boolean values.
    normalized: dict[str, Any] = {"version": CONFIG_VERSION}
    for section in ("components", "gpu_items", "network_items"):
        value = data.get(section, {})
        if isinstance(value, dict):
            normalized[section] = {
                str(key): item for key, item in value.items() if isinstance(item, bool)
            }
        else:
            normalized[section] = {}

    drives = data.get("drives", {})
    normalized_drives: dict[str, dict[str, bool]] = {}
    if isinstance(drives, dict):
        for device, partitions in drives.items():
            if not isinstance(partitions, dict):
                continue
            normalized_drives[str(device)] = {
                str(letter): selected
                for letter, selected in partitions.items()
                if isinstance(selected, bool)
            }
    normalized["drives"] = normalized_drives

    display_mode = data.get("display_mode", "tray")
    normalized["display_mode"] = display_mode if display_mode in {"tray", "overlay"} else "tray"
    position = data.get("overlay_position")
    if (isinstance(position, dict) and isinstance(position.get("x"), int)
            and isinstance(position.get("y"), int)):
        normalized_position = {"x": position["x"], "y": position["y"]}
        columns = position.get("columns")
        if isinstance(columns, int) and not isinstance(columns, bool) and 1 <= columns <= 128:
            normalized_position["columns"] = columns
        normalized["overlay_position"] = normalized_position
    else:
        normalized["overlay_position"] = None

    transparency = data.get(
        "overlay_transparency_percent", DEFAULT_OVERLAY_TRANSPARENCY_PERCENT
    )
    if isinstance(transparency, bool) or not isinstance(transparency, (int, float)):
        transparency = DEFAULT_OVERLAY_TRANSPARENCY_PERCENT
    normalized["overlay_transparency_percent"] = max(
        0, min(MAX_OVERLAY_TRANSPARENCY_PERCENT, int(round(transparency)))
    )
    return normalized


def merge_config(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
) -> dict[str, Any]:
    """Merge current hardware selections while retaining settings for absent devices."""
    previous = previous if isinstance(previous, dict) else {}
    merged: dict[str, Any] = {"version": CONFIG_VERSION}

    for section in ("components", "gpu_items", "network_items"):
        merged[section] = dict(previous.get(section, {}))
        merged[section].update(current.get(section, {}))

    merged["drives"] = {
        str(device): dict(partitions)
        for device, partitions in previous.get("drives", {}).items()
        if isinstance(partitions, dict)
    }
    for device, partitions in current.get("drives", {}).items():
        merged["drives"].setdefault(str(device), {}).update(partitions)

    display_mode = current.get("display_mode", previous.get("display_mode", "tray"))
    merged["display_mode"] = display_mode if display_mode in {"tray", "overlay"} else "tray"
    merged["overlay_position"] = current.get(
        "overlay_position", previous.get("overlay_position")
    )
    position = merged["overlay_position"]
    if not (isinstance(position, dict) and isinstance(position.get("x"), int)
            and isinstance(position.get("y"), int)):
        merged["overlay_position"] = None
    else:
        normalized_position = {"x": position["x"], "y": position["y"]}
        columns = position.get("columns")
        if isinstance(columns, int) and not isinstance(columns, bool) and 1 <= columns <= 128:
            normalized_position["columns"] = columns
        merged["overlay_position"] = normalized_position

    transparency = current.get(
        "overlay_transparency_percent",
        previous.get("overlay_transparency_percent", DEFAULT_OVERLAY_TRANSPARENCY_PERCENT),
    )
    if isinstance(transparency, bool) or not isinstance(transparency, (int, float)):
        transparency = DEFAULT_OVERLAY_TRANSPARENCY_PERCENT
    merged["overlay_transparency_percent"] = max(
        0, min(MAX_OVERLAY_TRANSPARENCY_PERCENT, int(round(transparency)))
    )

    return merged


def save_config(
    settings: dict[str, Any],
    path: str | os.PathLike[str] | None = None,
    previous: dict[str, Any] | None = None,
) -> Path:
    """Atomically write the merged selection settings beside the executable."""
    config_path = Path(path) if path is not None else get_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config = merge_config(previous, settings)
    temporary_path = config_path.with_name(config_path.name + ".tmp")

    try:
        with temporary_path.open("w", encoding="utf-8", newline="\n") as file:
            json.dump(config, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_path, config_path)
    except Exception:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    print(f"[INFO] Selection config saved: {config_path}")
    return config_path
