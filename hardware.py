"""Hardware discovery for SmartTaskMonitor (Windows)."""
from __future__ import annotations

import psutil
import wmi

from gpu_monitor import discover_gpus


def safe_call(func, name):
    try:
        return func()
    except Exception as exc:
        print(f"[WARN] {name} could not be loaded: {exc}")
        return None


def get_physical_drives_with_partitions_and_labels():
    """Return physical disks mapped to their logical drive letters and labels."""
    connection = wmi.WMI()
    drive_map = {}
    for disk in connection.Win32_DiskDrive():
        disk_id = disk.DeviceID.split("\\")[-1].upper()
        drive_map.setdefault(disk_id, [])
        for partition in disk.associators("Win32_DiskDriveToDiskPartition"):
            for logical_disk in partition.associators("Win32_LogicalDiskToPartition"):
                letter = logical_disk.DeviceID.upper().strip()
                if not any(item["letter"] == letter for item in drive_map[disk_id]):
                    drive_map[disk_id].append({"letter": letter, "label": logical_disk.VolumeName or "Kein Name"})
    print("[DEBUG] Drive Info:", drive_map)
    return drive_map


def get_cpu_info():
    cpu_freq = psutil.cpu_freq()
    return {
        "logical_cores": psutil.cpu_count(logical=True),
        "physical_cores": psutil.cpu_count(logical=False),
        "frequency": round(cpu_freq.max) if cpu_freq else None,
    }


def get_ram_info():
    mem = psutil.virtual_memory()
    result = {"total_gb": round(mem.total / 1024**3), "available_gb": round(mem.available / 1024**3)}
    print("[DEBUG] RAM Info:", result)
    return result


def get_network_adapters():
    connection = wmi.WMI()
    adapters = [nic.Description for nic in connection.Win32_NetworkAdapterConfiguration(IPEnabled=True)
                if getattr(nic, "Description", None)]
    print("[DEBUG] Network Adapters:", adapters)
    return adapters


def detect_hardware() -> dict:
    drive_map = safe_call(get_physical_drives_with_partitions_and_labels, "Drives") or {}
    cpu_info = safe_call(get_cpu_info, "CPU") or {}
    ram_info = safe_call(get_ram_info, "RAM") or {}
    network_adapters = safe_call(get_network_adapters, "Network adapters") or []
    gpu_info, gpu_backend = discover_gpus()
    if not gpu_info:
        print("[INFO] No supported GPU monitoring interface available; continuing without GPU data.")
    return {
        "cpu_info": cpu_info,
        "ram_info": ram_info,
        "gpu_info": gpu_info,
        "network_adapters": network_adapters,
        "drive_map": drive_map,
        "_nvidia_available": any(gpu["vendor"] == "nvidia" for gpu in gpu_info),
        "_amd_available": any(gpu["vendor"] == "amd" for gpu in gpu_info),
        "_gpu_backend": gpu_backend,
    }


if __name__ == "__main__":
    import time
    print("[INFO] Starting hardware detection...\n")
    info = detect_hardware()
    for key, value in info.items():
        if not key.startswith("_"):
            print(f"[RESULT] {key}: {value}")
    time.sleep(1)
    print("[INFO] Hardware detection finished.")
