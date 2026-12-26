"""Windows GPU discovery and monitoring backends (NVML/NVIDIA-SMI, AMD-SMI/ROCm-SMI)."""
from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import threading
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True)
class GPUInfo:
    id: str
    vendor: str
    backend: str
    index: int
    name: str
    memory_total_bytes: int | None = None
    memory_used_bytes: int | None = None
    utilization_percent: float | None = None
    temperature_c: float | None = None
    temperature_limit_c: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for key in ("value", "current", "used", "total", "hotspot", "edge", "average"):
            if key in value:
                result = _number(value[key])
                if result is not None:
                    return result
        for nested in value.values():
            result = _number(nested)
            if result is not None:
                return result
        return None
    match = re.search(r"-?\d+(?:[.,]\d+)?", str(value).replace(",", "."))
    return float(match.group()) if match else None


def _bytes(value: Any, unit: str = "bytes") -> int | None:
    number = _number(value)
    if number is None:
        return None
    unit = unit.lower()
    factor = 1 if unit in {"b", "byte", "bytes"} else 1024 if unit in {"kib", "kb"} else 1024**2 if unit in {"mib", "mb"} else 1024**3 if unit in {"gib", "gb"} else 1
    return int(number * factor)


def _run(command: list[str], timeout: float = 5.0) -> str:
    completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or f"Exit code {completed.returncode}").strip())
    output = completed.stdout.strip()
    if not output:
        raise RuntimeError("Command returned no output")
    return output


class NvidiaProvider:
    def __init__(self) -> None:
        self.backend: str | None = None
        self._nvml: Any = None
        self._executable: str | None = None
        self._precheck_complete = False
        self._fallback_attempted = False
        self._disabled = False

    def precheck(self) -> list[GPUInfo]:
        """Detect the NVIDIA backend once for this application session."""
        if self._precheck_complete:
            return []
        self._precheck_complete = True

        try:
            import pynvml
            pynvml.nvmlInit()
            count = pynvml.nvmlDeviceGetCount()
            devices = []
            for index in range(count):
                handle = pynvml.nvmlDeviceGetHandleByIndex(index)
                name = pynvml.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):
                    name = name.decode(errors="replace")
                memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
                try:
                    limit = pynvml.nvmlDeviceGetTemperatureThreshold(
                        handle, pynvml.NVML_TEMPERATURE_THRESHOLD_GPU_MAX
                    )
                except Exception:
                    limit = None
                devices.append(GPUInfo(
                    f"nvidia-{index}", "nvidia", "pynvml", index, str(name),
                    int(memory.total), int(memory.used), temperature_limit_c=limit,
                ))
            if devices:
                self._nvml = pynvml
                self.backend = "pynvml"
                return devices
            pynvml.nvmlShutdown()
        except Exception as exc:
            print(f"[WARN] NVML precheck failed: {exc}")
            try:
                if "pynvml" in locals():
                    pynvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml = None

        try:
            self._executable = shutil.which("nvidia-smi")
            if not self._executable:
                raise FileNotFoundError("nvidia-smi not found")
            output = _run([
                self._executable,
                "--query-gpu=name,memory.total,memory.used",
                "--format=csv,noheader,nounits",
            ])
            devices = self.parse_csv(output)
            if not devices:
                raise RuntimeError("nvidia-smi returned no GPUs")
            self.backend = "nvidia-smi"
            return devices
        except Exception as exc:
            print(f"[WARN] nvidia-smi precheck failed: {exc}")
            self.backend = None
            self._executable = None
            self._disabled = True
            return []

    @staticmethod
    def parse_csv(output: str) -> list[GPUInfo]:
        devices = []
        for index, row in enumerate(csv.reader(output.splitlines(), skipinitialspace=True)):
            if len(row) < 1 or not row[0].strip():
                continue
            total = _bytes(row[1], "MiB") if len(row) > 1 and row[1].strip() not in {"[N/A]", "N/A"} else None
            used = _bytes(row[2], "MiB") if len(row) > 2 and row[2].strip() not in {"[N/A]", "N/A"} else None
            devices.append(GPUInfo(f"nvidia-{index}", "nvidia", "nvidia-smi", index, row[0].strip(), total, used))
        return devices

    def _poll_smi(self) -> list[GPUInfo]:
        executable = self._executable or shutil.which("nvidia-smi")
        if not executable:
            raise FileNotFoundError("nvidia-smi not found")
        output = _run([
            executable,
            "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu",
            "--format=csv,noheader,nounits",
        ])
        result = []
        for index, row in enumerate(csv.reader(output.splitlines(), skipinitialspace=True)):
            if not row:
                continue
            vals = [value.strip() for value in row]
            total = _bytes(vals[1], "MiB") if len(vals) > 1 and vals[1] not in {"[N/A]", "N/A"} else None
            used = _bytes(vals[2], "MiB") if len(vals) > 2 and vals[2] not in {"[N/A]", "N/A"} else None
            util = _number(vals[3]) if len(vals) > 3 and vals[3] not in {"[N/A]", "N/A"} else None
            temp = _number(vals[4]) if len(vals) > 4 and vals[4] not in {"[N/A]", "N/A"} else None
            result.append(GPUInfo(
                f"nvidia-{index}", "nvidia", "nvidia-smi", index,
                vals[0], total, used, util, temp,
            ))
        if not result:
            raise RuntimeError("nvidia-smi returned no parseable GPUs")
        return result

    def poll(self) -> list[GPUInfo]:
        if self._disabled or not self.backend:
            return []

        if self.backend == "pynvml" and self._nvml:
            try:
                result = []
                for index in range(self._nvml.nvmlDeviceGetCount()):
                    handle = self._nvml.nvmlDeviceGetHandleByIndex(index)
                    name = self._nvml.nvmlDeviceGetName(handle)
                    if isinstance(name, bytes):
                        name = name.decode(errors="replace")
                    mem = self._nvml.nvmlDeviceGetMemoryInfo(handle)
                    try:
                        util = self._nvml.nvmlDeviceGetUtilizationRates(handle).gpu
                    except Exception:
                        util = None
                    try:
                        temp = self._nvml.nvmlDeviceGetTemperature(handle, self._nvml.NVML_TEMPERATURE_GPU)
                    except Exception:
                        temp = None
                    try:
                        limit = self._nvml.nvmlDeviceGetTemperatureThreshold(
                            handle, self._nvml.NVML_TEMPERATURE_THRESHOLD_GPU_MAX
                        )
                    except Exception:
                        limit = None
                    result.append(GPUInfo(
                        f"nvidia-{index}", "nvidia", "pynvml", index, str(name),
                        int(mem.total), int(mem.used), util, temp, limit,
                    ))
                return result
            except Exception as exc:
                print(f"[WARN] NVML polling failed; trying nvidia-smi fallback: {exc}")
                try:
                    self._nvml.nvmlShutdown()
                except Exception:
                    pass
                self._nvml = None
                if self._fallback_attempted:
                    self.backend = None
                    self._disabled = True
                    return []
                self._fallback_attempted = True
                try:
                    result = self._poll_smi()
                    self.backend = "nvidia-smi"
                    return result
                except Exception as fallback_exc:
                    print(f"[WARN] nvidia-smi fallback failed: {fallback_exc}")
                    self.backend = None
                    self._disabled = True
                    return []

        if self.backend == "nvidia-smi":
            try:
                return self._poll_smi()
            except Exception as exc:
                print(f"[WARN] nvidia-smi polling failed; disabling NVIDIA monitoring: {exc}")
                self.backend = None
                self._disabled = True
                return []

        return []


class AmdProvider:
    def __init__(self) -> None:
        self.backend: str | None = None
        self.executable: str | None = None
        self._device_names: dict[int, str] = {}
        self._precheck_complete = False
        self._fallback_attempted = False
        self._disabled = False

    @staticmethod
    def _flatten(data: Any) -> list[dict[str, Any]]:
        if isinstance(data, list):
            records = []
            for item in data:
                records.extend(AmdProvider._flatten(item))
            return records
        if not isinstance(data, dict):
            return []
        gpu_value = data.get("gpu")
        if isinstance(gpu_value, list):
            return AmdProvider._flatten(gpu_value)
        if isinstance(gpu_value, dict):
            nested = AmdProvider._flatten(gpu_value)
            if nested:
                return nested
        record_keys = {"product_name", "gpu_name", "market_name", "card series", "vram_total",
                       "vram_used", "gpu_usage", "average_gfx_activity", "temperature", "gpu_id",
                       "index", "vram_usage", "memory_usage"}
        normalized = {re.sub(r"[^a-z0-9]", "", str(key).lower()) for key in data}
        if normalized.intersection({re.sub(r"[^a-z0-9]", "", key) for key in record_keys}):
            return [data]
        records = []
        for value in data.values():
            if isinstance(value, (dict, list)):
                records.extend(AmdProvider._flatten(value))
        return records or [data]

    @staticmethod
    def _flatten_fields(item: dict[str, Any]) -> dict[str, Any]:
        """Expose nested AMD-SMI metric fields while retaining original values."""
        flattened = dict(item)
        for value in item.values():
            if isinstance(value, dict):
                flattened.update(AmdProvider._flatten_fields(value))
        return flattened

    @staticmethod
    def _field(item: dict[str, Any], *needles: str) -> Any:
        for key, value in item.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if any(re.sub(r"[^a-z0-9]", "", needle.lower()) in normalized for needle in needles):
                return value
        return None

    @classmethod
    def parse_json(cls, output: str, backend: str) -> list[GPUInfo]:
        data = json.loads(output)
        devices = []
        for index, raw_item in enumerate(cls._flatten(data)):
            item = cls._flatten_fields(raw_item)
            name = cls._field(item, "product_name", "gpu_name", "name", "market_name", "card_series")
            if isinstance(name, dict):
                name = name.get("value") or name.get("name")
            if not name:
                name = f"AMD GPU {index}"
            total = cls._field(item, "vram_total", "memory_total", "total_vram", "mem_total", "total_memory")
            used = cls._field(item, "vram_used", "memory_used", "used_vram", "mem_used", "used_memory")
            vram_usage = cls._field(item, "vram_usage", "memory_usage")
            if isinstance(vram_usage, dict):
                total = total if total is not None else vram_usage.get("total")
                used = used if used is not None else vram_usage.get("used")
            util = cls._field(item, "gpu_usage", "gpu_util", "utilization", "gfx_activity", "average_gfx_activity", "gpu_use")
            temp = cls._field(item, "temperature", "temp", "sensor_edge")
            total_unit = "MiB" if "MiB" in str(total) else "bytes"
            used_unit = "MiB" if "MiB" in str(used) else "bytes"
            total_num = _number(total)
            used_num = _number(used)
            # ROCm SMI and AMD SMI commonly report VRAM in MB when values are scalar.
            total_bytes = _bytes(total_num, total_unit) if total_num is not None else None
            used_bytes = _bytes(used_num, used_unit) if used_num is not None else None
            if total_num is not None and total_unit == "bytes" and total_num < 1024**3:
                total_bytes = _bytes(total_num, "MiB")
            if used_num is not None and used_unit == "bytes" and used_num < 1024**3:
                used_bytes = _bytes(used_num, "MiB")
            devices.append(GPUInfo(f"amd-{index}", "amd", backend, index, str(name), total_bytes, used_bytes, _number(util), _number(temp), 100.0))
        return devices

    def _try_backend(self, backend: str) -> list[GPUInfo]:
        exe = shutil.which(backend)
        if not exe:
            raise FileNotFoundError(f"{backend} not found")
        if backend == "amd-smi":
            commands = ([exe, "static", "--json"], [exe, "metric", "--json"])
        else:
            commands = ([exe, "--showproductname", "--showmeminfo", "vram", "--showuse", "--showtemp", "--json"],
                        [exe, "--showproductname", "--showmeminfo", "vram", "--showuse", "--showtemp"])
        last_error: Exception | None = None
        for command in commands:
            try:
                output = _run(command)
                devices = self.parse_json(output, backend) if output.lstrip().startswith(("{", "[")) else []
                if devices:
                    self.backend, self.executable = backend, exe
                    self._device_names = {device.index: device.name for device in devices}
                    return devices
                # Some ROCm SMI versions emit JSON only when the flag is supported.
                raise RuntimeError("No parseable AMD GPU records in command output")
            except Exception as exc:
                last_error = exc
        raise RuntimeError(str(last_error or "AMD query failed"))

    def precheck(self) -> list[GPUInfo]:
        """Detect AMD-SMI/ROCm-SMI once for this application session."""
        if self._precheck_complete:
            return []
        self._precheck_complete = True

        for backend in ("amd-smi", "rocm-smi"):
            try:
                devices = self._try_backend(backend)
                if devices:
                    return devices
            except Exception as exc:
                print(f"[WARN] {backend} precheck failed: {exc}")

        self.backend = self.executable = None
        self._disabled = True
        return []

    def poll(self) -> list[GPUInfo]:
        """Poll only the selected backend; never rerun startup prechecks."""
        if self._disabled or not self.backend:
            return []

        try:
            exe = self.executable
            if not exe:
                raise FileNotFoundError(f"{self.backend} executable is unavailable")
            if self.backend == "amd-smi":
                output = _run([exe, "metric", "--json"])
                devices = self.parse_json(output, self.backend)
                if not devices:
                    output = _run([exe, "static", "--json"])
                    devices = self.parse_json(output, self.backend)
            else:
                output = _run([
                    exe, "--showproductname", "--showmeminfo", "vram",
                    "--showuse", "--showtemp", "--json",
                ])
                devices = self.parse_json(output, self.backend)

            if not devices:
                raise RuntimeError("No usable AMD metrics returned")
            for device in devices:
                device.name = self._device_names.get(device.index, device.name)
            return devices

        except Exception as exc:
            failed_backend = self.backend
            print(f"[WARN] {failed_backend} polling failed: {exc}")
            # Runtime fallback is attempted at most once and only to the
            # lower-priority utility. A failed fallback disables AMD polling.
            if failed_backend == "amd-smi" and not self._fallback_attempted:
                self._fallback_attempted = True
                try:
                    devices = self._try_backend("rocm-smi")
                    if devices:
                        return devices
                except Exception as fallback_exc:
                    print(f"[WARN] rocm-smi fallback failed: {fallback_exc}")
            self.backend = self.executable = None
            self._disabled = True
            return []



class GPUBackend:
    """Prechecks each vendor independently and polls all detected GPUs together."""
    def __init__(self) -> None:
        self.nvidia = NvidiaProvider()
        self.amd = AmdProvider()
        self._lock = threading.Lock()
        self._precheck_complete = False
        self._initial_devices: list[GPUInfo] = []

    def precheck(self) -> list[dict[str, Any]]:
        """Run vendor detection once and return the cached startup inventory."""
        with self._lock:
            if not self._precheck_complete:
                self._initial_devices = self.nvidia.precheck() + self.amd.precheck()
                self._precheck_complete = True
            return [device.to_dict() for device in self._initial_devices]

    def poll(self) -> list[dict[str, Any]]:
        with self._lock:
            devices = self.nvidia.poll() + self.amd.poll()
        return [device.to_dict() for device in devices]

    def shutdown(self) -> None:
        if self.nvidia._nvml:
            try:
                self.nvidia._nvml.nvmlShutdown()
            except Exception:
                pass
            self.nvidia._nvml = None


def discover_gpus() -> tuple[list[dict[str, Any]], GPUBackend]:
    backend = GPUBackend()
    try:
        return backend.precheck(), backend
    except Exception as exc:
        print(f"[WARN] GPU precheck failed; continuing without GPU data: {exc}")
        return [], backend
