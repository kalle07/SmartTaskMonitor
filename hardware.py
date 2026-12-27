"""Hardware discovery for SmartTaskMonitor (Windows)."""
from __future__ import annotations

import psutil

from gpu_monitor import discover_gpus
from wmi_access import exec_query, wmi_session


def safe_call(func, name):
    try:
        return func()
    except Exception as exc:
        print(f"[WARN] {name} could not be loaded: {exc}")
        return None


def get_physical_drives_with_partitions_and_labels():
    """Return physical disks mapped to their logical drive letters and labels."""
    drive_map = {}
    with wmi_session() as connection:
        disks = exec_query(connection, "SELECT DeviceID FROM Win32_DiskDrive")
        for disk in disks:
            disk_id = str(disk.DeviceID).split("\\")[-1].upper()
            drive_map.setdefault(disk_id, [])
            partitions = disk.Associators_("Win32_DiskDriveToDiskPartition")
            for partition in partitions:
                logical_disks = partition.Associators_("Win32_LogicalDiskToPartition")
                for logical_disk in logical_disks:
                    letter = str(logical_disk.DeviceID).upper().strip()
                    if not any(item["letter"] == letter for item in drive_map[disk_id]):
                        drive_map[disk_id].append({
                            "letter": letter,
                            "label": getattr(logical_disk, "VolumeName", None) or "Kein Name",
                        })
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
    query = (
        "SELECT Description FROM Win32_NetworkAdapterConfiguration "
        "WHERE IPEnabled = TRUE"
    )
    with wmi_session() as connection:
        adapters = [
            str(nic.Description)
            for nic in exec_query(connection, query)
            if getattr(nic, "Description", None)
        ]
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
