"""Windows GPU discovery via NVML, vendor utilities, and WDDM."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import subprocess
import threading
from dataclasses import asdict, dataclass, field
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
    pci_bus: str | None = None
    pci_domain: str | None = None
    memory_kind: str = "dedicated"
    metric_sources: dict[str, str] = field(default_factory=dict)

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


def _valid_temperature(value: Any) -> bool:
    """Return whether a GPU temperature is a real, displayable reading."""
    number = _number(value)
    return number is not None and 0.0 < number <= 150.0


def _bytes(value: Any, unit: str = "bytes") -> int | None:
    number = _number(value)
    if number is None:
        return None
    unit = unit.lower()
    factor = 1 if unit in {"b", "byte", "bytes"} else 1024 if unit in {"kib", "kb"} else 1024**2 if unit in {"mib", "mb"} else 1024**3 if unit in {"gib", "gb"} else 1
    return int(number * factor)


def _nvidia_id(index: int, uuid: Any) -> str:
    if isinstance(uuid, bytes):
        uuid = uuid.decode(errors="replace")
    if uuid and str(uuid).lower().startswith("gpu-"):
        digest = hashlib.sha256(str(uuid).casefold().encode()).hexdigest()[:24]
        return f"nvidia-uuid-{digest}"
    return f"nvidia-{index}"


def _nvml_id(api: Any, handle: Any, index: int) -> str:
    try:
        return _nvidia_id(index, api.nvmlDeviceGetUUID(handle))
    except Exception:
        return f"nvidia-{index}"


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
        self._device_ids: dict[int, str] = {}
        self._temperature_disabled: set[tuple[str, int]] = set()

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
                    _nvml_id(pynvml, handle, index), "nvidia", "pynvml", index, str(name),
                    int(memory.total), int(memory.used), temperature_limit_c=limit,
                    metric_sources={"memory": "pynvml", "temperature_limit": "pynvml"},
                ))
            if devices:
                self._device_ids = {device.index: device.id for device in devices}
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
                "--query-gpu=name,memory.total,memory.used,uuid",
                "--format=csv,noheader,nounits",
            ])
            devices = self.parse_csv(output)
            if not devices:
                raise RuntimeError("nvidia-smi returned no GPUs")
            self._device_ids = {device.index: device.id for device in devices}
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
            identity = _nvidia_id(index, row[3].strip() if len(row) > 3 else None)
            devices.append(GPUInfo(
                identity, "nvidia", "nvidia-smi", index, row[0].strip(), total, used,
                metric_sources={"memory": "nvidia-smi"},
            ))
        return devices

    def _poll_smi(self) -> list[GPUInfo]:
        executable = self._executable or shutil.which("nvidia-smi")
        if not executable:
            raise FileNotFoundError("nvidia-smi not found")

        # When every known device has an unavailable/zero temperature, stop
        # requesting that field from nvidia-smi. Other metrics keep polling.
        indices = set(self._device_ids) or {0}
        include_temperature = any(
            ("nvidia-smi", index) not in self._temperature_disabled
            for index in indices
        )
        fields = ["name", "memory.total", "memory.used", "utilization.gpu"]
        if include_temperature:
            fields.append("temperature.gpu")
        fields.append("uuid")
        output = _run([
            executable,
            f"--query-gpu={','.join(fields)}",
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
            temp_index = 4 if include_temperature else None
            uuid_index = 5 if include_temperature else 4
            temp = (
                _number(vals[temp_index])
                if temp_index is not None and len(vals) > temp_index
                and vals[temp_index] not in {"[N/A]", "N/A"}
                else None
            )
            if include_temperature and not _valid_temperature(temp):
                self._temperature_disabled.add(("nvidia-smi", index))
                temp = None
            identity = self._device_ids.get(index) or _nvidia_id(
                index, vals[uuid_index] if len(vals) > uuid_index else None
            )
            self._device_ids.setdefault(index, identity)
            result.append(GPUInfo(
                identity,
                "nvidia", "nvidia-smi", index, vals[0], total, used, util,
                temp if _valid_temperature(temp) else None,
                metric_sources={
                    **({"memory": "nvidia-smi"} if total is not None or used is not None else {}),
                    **({"utilization": "nvidia-smi"} if util is not None else {}),
                    **({"temperature": "nvidia-smi"} if _valid_temperature(temp) else {}),
                },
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
                    temp = None
                    temperature_key = ("pynvml", index)
                    if temperature_key not in self._temperature_disabled:
                        try:
                            temp = self._nvml.nvmlDeviceGetTemperature(
                                handle, self._nvml.NVML_TEMPERATURE_GPU
                            )
                        except Exception:
                            temp = None
                        if not _valid_temperature(temp):
                            self._temperature_disabled.add(temperature_key)
                            temp = None
                    limit = None
                    if temp is not None:
                        try:
                            limit = self._nvml.nvmlDeviceGetTemperatureThreshold(
                                handle, self._nvml.NVML_TEMPERATURE_THRESHOLD_GPU_MAX
                            )
                        except Exception:
                            limit = None
                    identity = self._device_ids.get(index) or _nvml_id(self._nvml, handle, index)
                    self._device_ids.setdefault(index, identity)
                    result.append(GPUInfo(
                        identity, "nvidia", "pynvml", index,
                        str(name), int(mem.total), int(mem.used), util, temp, limit,
                        metric_sources={
                            "memory": "pynvml",
                            **({"utilization": "pynvml"} if util is not None else {}),
                            **({"temperature": "pynvml"} if temp is not None else {}),
                            **({"temperature_limit": "pynvml"} if limit is not None else {}),
                        },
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
        self._device_ids: dict[int, str] = {}
        self._device_ids_by_bus: dict[str, str] = {}
        self._device_buses: dict[int, str] = {}
        self._device_totals: dict[int, int] = {}
        self._temperature_disabled: set[tuple[str, int]] = set()
        self._precheck_complete = False
        self._fallback_attempted = False
        self._disabled = False

    @staticmethod
    def _flatten(data: Any) -> list[dict[str, Any]]:
        if isinstance(data, list):
            records: list[dict[str, Any]] = []
            for item in data:
                records.extend(AmdProvider._flatten(item))
            return records
        if not isinstance(data, dict) or not data:
            return []
        gpu_value = data.get("gpu")
        if isinstance(gpu_value, list):
            nested = AmdProvider._flatten(gpu_value)
            if nested:
                return nested
        if gpu_value is not None or any(str(k).lower().startswith("vram ") for k in data):
            return [data]
        if all(re.fullmatch(r"card\d+", str(key)) for key in data):
            return [dict(record, gpu=int(key[4:])) for key, record in data.items()
                    if isinstance(record, dict)]
        record_keys = {
            "product_name", "gpu_name", "market_name", "card series", "vram_total",
            "vram_used", "gpu_usage", "average_gfx_activity", "temperature", "gpu_id",
            "index", "vram_usage", "memory_usage",
        }
        normalized = {re.sub(r"[^a-z0-9]", "", str(key).lower()) for key in data}
        if normalized.intersection({re.sub(r"[^a-z0-9]", "", key) for key in record_keys}):
            return [data]
        records = []
        for value in data.values():
            if isinstance(value, (dict, list)):
                records.extend(AmdProvider._flatten(value))
        return records

    @staticmethod
    def _flatten_fields(item: dict[str, Any]) -> dict[str, Any]:
        """Expose nested AMD-SMI metric fields while retaining original keys."""
        flattened = dict(item)
        for key, value in item.items():
            if isinstance(value, dict):
                nested = AmdProvider._flatten_fields(value)
                for nested_key, nested_value in nested.items():
                    flattened.setdefault(f"{key}.{nested_key}", nested_value)
                    flattened.setdefault(nested_key, nested_value)
        return flattened

    @staticmethod
    def _field_entry(item: dict[str, Any], *needles: str) -> tuple[str | None, Any]:
        normalized_needles = tuple(
            re.sub(r"[^a-z0-9]", "", needle.lower()) for needle in needles
        )
        for key, value in item.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if any(needle in normalized for needle in normalized_needles):
                return str(key), value
        return None, None

    @classmethod
    def _memory_bytes(
        cls, item: dict[str, Any], field_names: tuple[str, ...],
        backend: str, fallback_value: Any = None, fallback_key: str | None = None,
    ) -> int | None:
        key, value = cls._field_entry(item, *field_names)
        if value is None and fallback_value is not None:
            key, value = fallback_key, fallback_value
        if value is None:
            return None

        # Prefer units explicitly encoded in either the JSON field name or value.
        text = f"{key or ''} {value}"
        unit_match = re.search(
            r"(?:\((bytes?|b|kib|kb|mib|mb|gib|gb)\)|\b(bytes?|kib|kb|mib|mb|gib|gb)\b)",
            text, re.I,
        )
        if unit_match:
            unit = next(group for group in unit_match.groups() if group)
            return _bytes(value, unit)

        # ROCm-SMI's scalar VRAM values are bytes; AMD-SMI's unlabelled
        # vram_usage scalar values are MiB. Never infer units from magnitude.
        default_unit = "bytes" if backend == "rocm-smi" else "MiB"
        return _bytes(value, default_unit)

    @staticmethod
    def _pci_address(value: Any) -> tuple[str | None, str | None]:
        # Preserve the optional PCI domain (e.g. 0000:03:00.0). Dropping it
        # can collide on systems with more than one PCI segment.
        match = re.search(
            r"((?:[0-9a-f]{4}:)?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7])\b",
            str(value), re.I,
        )
        if not match:
            return None, None
        address = match.group(1).lower()
        domain = address.split(":", 1)[0] if address.count(":") == 2 else None
        return address, domain

    @classmethod
    def parse_json(cls, output: str, backend: str) -> list[GPUInfo]:
        data = json.loads(output)
        devices = []
        for ordinal, raw_item in enumerate(cls._flatten(data)):
            item = cls._flatten_fields(raw_item)
            raw_index = raw_item.get("gpu", raw_item.get("gpu_id", raw_item.get("index")))
            index = int(raw_index) if isinstance(raw_index, (str, int)) and str(raw_index).isdecimal() else ordinal
            name = cls._field_entry(item, "product_name", "gpu_name", "name", "market_name", "card_series")[1]
            if isinstance(name, dict):
                name = name.get("value") or name.get("name")
            if not name:
                name = f"AMD GPU {index}"

            vram_usage = cls._field_entry(item, "vram_usage", "memory_usage")[1]
            nested_total = vram_usage.get("total") if isinstance(vram_usage, dict) else None
            nested_used = vram_usage.get("used") if isinstance(vram_usage, dict) else None
            total_bytes = cls._memory_bytes(
                item, ("vram_total", "memory_total", "total_vram", "mem_total",
                      "total_memory", "VRAM Total Memory"),
                backend, nested_total, "vram_usage.total",
            )
            used_bytes = cls._memory_bytes(
                item, ("vram_used", "memory_used", "used_vram", "mem_used",
                      "used_memory", "VRAM Used Memory"),
                backend, nested_used, "vram_usage.used",
            )

            util = cls._field_entry(
                item, "gpu_usage", "gpu_util", "utilization", "gfx_activity",
                "average_gfx_activity", "gpu_use",
            )[1]
            temp = cls._field_entry(item, "temperature", "temp", "sensor_edge")[1]
            address_value = cls._field_entry(item, "bdf", "pci_bus", "bus_id")[1]
            pci, domain = cls._pci_address(address_value)
            load, degrees = _number(util), _number(temp)
            if total_bytes is not None and total_bytes < 0:
                total_bytes = None
            if used_bytes is not None and used_bytes < 0:
                used_bytes = None
            load = load if load is not None and 0 <= load <= 100 else None
            degrees = degrees if degrees is not None and 0 < degrees <= 150 else None
            if (not pci and name == f"AMD GPU {index}"
                    and all(value is None for value in (total_bytes, used_bytes, load, degrees))):
                continue

            identity = f"amd-pci-{pci}" if pci else f"amd-{index}"
            sources = {}
            if total_bytes is not None or used_bytes is not None:
                sources["memory"] = backend
            if load is not None:
                sources["utilization"] = backend
            if degrees is not None:
                sources["temperature"] = backend
            devices.append(GPUInfo(
                identity, "amd", backend, index, str(name), total_bytes, used_bytes,
                load, degrees, pci_bus=pci, pci_domain=domain,
                metric_sources=sources,
            ))
        return devices

    def _stabilize_identities(self, devices: list[GPUInfo]) -> list[GPUInfo]:
        """Keep startup IDs when the active AMD backend changes or adds BDF data."""
        for device in devices:
            stable_id = (
                self._device_ids_by_bus.get(device.pci_bus)
                if device.pci_bus else None
            )
            if stable_id is None:
                stable_id = self._device_ids.get(device.index)
            if stable_id is None:
                stable_id = device.id
                self._device_ids[device.index] = stable_id
            device.id = stable_id
            if device.pci_bus:
                self._device_ids_by_bus.setdefault(device.pci_bus, stable_id)
                self._device_buses.setdefault(device.index, device.pci_bus)
            if device.memory_total_bytes:
                self._device_totals.setdefault(device.index, device.memory_total_bytes)
            if device.name and device.name != f"AMD GPU {device.index}":
                self._device_names.setdefault(device.index, device.name)
        return devices

    def _try_backend(self, backend: str) -> list[GPUInfo]:
        exe = shutil.which(backend)
        if not exe:
            raise FileNotFoundError(f"{backend} not found")
        if backend == "amd-smi":
            commands = ([exe, "static", "--json"], [exe, "metric", "--json"])
        else:
            commands = ([exe, "--showproductname", "--showbus", "--showmeminfo", "vram",
                         "--showuse", "--showtemp", "--json"],)
        last_error: Exception | None = None
        for command in commands:
            try:
                output = _run(command)
                devices = self.parse_json(output, backend) if output.lstrip().startswith(("{", "[")) else []
                if devices:
                    self.backend, self.executable = backend, exe
                    self._stabilize_identities(devices)
                    self._device_names.update({device.index: device.name for device in devices})
                    self._device_buses.update({d.index: d.pci_bus for d in devices if d.pci_bus})
                    self._device_totals.update({d.index: d.memory_total_bytes for d in devices if d.memory_total_bytes})
                    return devices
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

    def _apply_temperature_support(self, devices: list[GPUInfo]) -> list[GPUInfo]:
        """Treat a missing/zero AMD temperature as an unsupported sensor."""
        for device in devices:
            sensor_key = (str(device.backend or self.backend or "unknown"), device.index)
            if sensor_key in self._temperature_disabled:
                device.temperature_c = None
                device.metric_sources.pop("temperature", None)
                continue
            if not _valid_temperature(device.temperature_c):
                self._temperature_disabled.add(sensor_key)
                device.temperature_c = None
                device.metric_sources.pop("temperature", None)
        return devices

    def poll(self) -> list[GPUInfo]:
        """Poll only the selected backend; the WDDM provider is managed separately."""
        if self._disabled or not self.backend:
            return []
        try:
            exe = self.executable
            if not exe:
                raise FileNotFoundError(f"{self.backend} executable is unavailable")
            if self.backend == "amd-smi":
                output = _run([exe, "metric", "--json"])
            else:
                command = [
                    exe, "--showproductname", "--showbus", "--showmeminfo", "vram",
                    "--showuse",
                ]
                known_indices = set(self._device_names) or {0}
                if any((self.backend, index) not in self._temperature_disabled
                       for index in known_indices):
                    command.append("--showtemp")
                command.append("--json")
                output = _run(command)
            devices = self.parse_json(output, self.backend)
            devices = self._apply_temperature_support(devices)
            if not any(d.utilization_percent is not None or d.temperature_c is not None
                       or d.memory_used_bytes is not None for d in devices):
                raise RuntimeError("No usable AMD metrics returned")
            for device in devices:
                if device.name == f"AMD GPU {device.index}":
                    device.name = self._device_names.get(device.index, device.name)
                device.pci_bus = device.pci_bus or self._device_buses.get(device.index)
                if device.pci_bus:
                    device.pci_domain = device.pci_bus.split(":", 1)[0] if device.pci_bus.count(":") == 2 else None
                    stable_id = self._device_ids_by_bus.get(device.pci_bus)
                    if stable_id is None:
                        stable_id = self._device_ids.get(
                            device.index, f"amd-pci-{device.pci_bus}"
                        )
                    self._device_ids_by_bus.setdefault(device.pci_bus, stable_id)
                    device.id = stable_id
                device.memory_total_bytes = device.memory_total_bytes or self._device_totals.get(device.index)
            return devices
        except Exception as exc:
            failed_backend = self.backend
            print(f"[WARN] {failed_backend} polling failed: {exc}")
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



def _pci_bdf_suffix(value: Any) -> str | None:
    """Return bus:device.function while deliberately excluding the PCI domain."""
    match = re.search(r"([0-9a-f]{2}:[0-9a-f]{2}\.[0-7])$", str(value or ""), re.I)
    return match.group(1).lower() if match else None


def _merge_amd(vendor_cards: list[dict[str, Any]], windows_cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge AMD-SMI and WDDM data without losing per-metric source attribution."""
    if not windows_cards:
        return vendor_cards

    remaining = list(vendor_cards)
    merged: list[dict[str, Any]] = []
    for native in windows_cards:
        bus = native.get("pci_bus")
        # PCI domains must match whenever both providers expose them. A
        # domainless WDDM address is not sufficient to match multiple cards.
        matches = [
            d for d in remaining
            if bus and d.get("pci_bus") == bus
            and (not native.get("pci_domain") or not d.get("pci_domain")
                 or native.get("pci_domain") == d.get("pci_domain"))
        ]
        if matches and len(matches) == 1:
            candidate = matches[0]
            # If either side lacks the PCI domain, require a unique address
            # across WDDM too. Equal domainless strings are not globally unique.
            if not (native.get("pci_domain") and candidate.get("pci_domain")):
                same_exact_address = sum(
                    d.get("pci_bus") == bus
                    and (not native.get("pci_domain") or not d.get("pci_domain")
                         or native.get("pci_domain") == d.get("pci_domain"))
                    for d in windows_cards
                )
                if same_exact_address != 1:
                    matches = []
        elif len(matches) > 1:
            matches = []

        if not matches and bus:
            # WDDM exposes only bus:device.function. Compare that suffix with
            # a full AMD BDF only when it is unique on both inventories. This
            # supports matching across providers without discarding PCI domain
            # information or accidentally pairing two cards from separate PCI
            # segments that share the same suffix.
            suffix = _pci_bdf_suffix(bus)
            if suffix:
                suffix_matches = [
                    d for d in remaining
                    if _pci_bdf_suffix(d.get("pci_bus")) == suffix
                    and (not native.get("pci_domain") or not d.get("pci_domain")
                         or native.get("pci_domain") == d.get("pci_domain"))
                ]
                same_suffix_in_windows = sum(
                    _pci_bdf_suffix(d.get("pci_bus")) == suffix
                    for d in windows_cards
                )
                if len(suffix_matches) == 1 and same_suffix_in_windows == 1:
                    matches = suffix_matches

        if not matches:
            # If no usable BDF match exists, use names only when unique on
            # both sides; a single-device system is also unambiguous.
            name_matches = [d for d in remaining if d.get("name") == native.get("name")]
            same_name_in_windows = sum(
                d.get("name") == native.get("name") for d in windows_cards
            )
            if len(windows_cards) == len(vendor_cards) == 1 and len(remaining) == 1:
                matches = list(remaining)
            elif len(name_matches) == 1 and same_name_in_windows == 1:
                matches = name_matches

        card = dict(native)
        sources = dict(native.get("metric_sources") or {})
        if len(matches) == 1:
            primary = matches[0]
            remaining.remove(primary)
            primary_sources = dict(primary.get("metric_sources") or {})
            for field_name, source_key in (
                ("temperature_c", "temperature"),
                ("temperature_limit_c", "temperature_limit"),
                ("utilization_percent", "utilization"),
            ):
                if primary.get(field_name) is not None:
                    card[field_name] = primary[field_name]
                    sources[source_key] = primary_sources.get(source_key, primary.get("backend", "unknown"))
            if native.get("memory_kind") != "shared" and primary.get("memory_total_bytes"):
                if primary.get("memory_used_bytes") is not None or not native.get("memory_total_bytes"):
                    for field_name in ("memory_kind", "memory_total_bytes", "memory_used_bytes"):
                        if field_name in primary:
                            card[field_name] = primary[field_name]
                    sources["memory"] = primary_sources.get("memory", primary.get("backend", "unknown"))
            card["pci_bus"] = primary.get("pci_bus") or native.get("pci_bus")
            card["pci_domain"] = primary.get("pci_domain") or native.get("pci_domain")

        card["metric_sources"] = sources
        distinct_sources = list(dict.fromkeys(sources.values()))
        card["backend"] = " + ".join(distinct_sources) if distinct_sources else native.get("backend", "WDDM")
        merged.append(card)

    # Add unmatched AMD devices only when a full PCI address proves that they
    # are distinct from every WDDM-discovered adapter. This avoids duplicates
    # when WDDM cannot expose the PCI domain.
    # Preserve vendor-only AMD adapters when their full BDF suffix is not
    # represented by WDDM. If a suffix is already present, its domain cannot
    # be inferred from WDDM's partial address, so treating it as distinct
    # would risk a duplicate or cross-domain collision.
    windows_suffixes = {
        suffix for suffix in (_pci_bdf_suffix(d.get("pci_bus")) for d in windows_cards)
        if suffix is not None
    }
    for extra in remaining:
        bus = extra.get("pci_bus")
        suffix = _pci_bdf_suffix(bus)
        if bus and extra.get("pci_domain") and suffix and suffix not in windows_suffixes:
            merged.append(dict(extra))
            windows_suffixes.add(suffix)
    return merged


class GPUBackend:
    """Precheck vendor APIs and WDDM once, then merge readings by physical GPU."""
    def __init__(self) -> None:
        self.nvidia = NvidiaProvider()
        self.amd = AmdProvider()
        self.windows = None
        self._lock = threading.Lock()
        self._precheck_complete = False
        self._initial_devices: list[dict[str, Any]] = []
        self._windows_inventory: list[dict[str, Any]] = []
        self._warned: set[str] = set()

    def _warn_once(self, source: str, exc: Exception) -> None:
        if source not in self._warned:
            self._warned.add(source)
            print(f"[WARN] {source} unavailable: {exc}")

    @staticmethod
    def _devices(nvidia: list[GPUInfo], amd: list[GPUInfo], windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        windows_amd = [card for card in windows if card["vendor"] == "amd"]
        intel = [card for card in windows if card["vendor"] == "intel"]
        nvidia_cards = [card.to_dict() for card in nvidia]
        amd_cards = [card.to_dict() for card in amd]
        # Native-only NVIDIA cards still carry per-field source metadata.
        for card in nvidia_cards:
            if not card.get("metric_sources"):
                card["metric_sources"] = {
                    key: card["backend"] for key, field_name in (
                        ("memory", "memory_total_bytes"),
                        ("utilization", "utilization_percent"),
                        ("temperature", "temperature_c"),
                    ) if card.get(field_name) is not None
                }
        for card in amd_cards:
            if not card.get("metric_sources"):
                card["metric_sources"] = {
                    key: card["backend"] for key, field_name in (
                        ("memory", "memory_total_bytes"),
                        ("utilization", "utilization_percent"),
                        ("temperature", "temperature_c"),
                    ) if card.get(field_name) is not None
                }
        return nvidia_cards + _merge_amd(amd_cards, windows_amd) + intel

    def _close_windows(self) -> None:
        if self.windows is not None:
            provider, self.windows = self.windows, None
            try:
                provider.shutdown()
            except Exception as exc:
                self._warn_once("Windows GPU cleanup", exc)

    def precheck(self) -> list[dict[str, Any]]:
        """Run each backend's startup detection once and cache the inventory."""
        with self._lock:
            if not self._precheck_complete:
                nvidia = self.nvidia.precheck()
                amd = self.amd.precheck()
                try:
                    from windows_gpu import WindowsGpuProvider
                    self.windows = WindowsGpuProvider()
                    self._windows_inventory = self.windows.precheck()
                except Exception as exc:
                    self._warn_once("Windows GPU discovery", exc)
                    self._close_windows()
                self._initial_devices = self._devices(nvidia, amd, self._windows_inventory)
                self._precheck_complete = True
            return [dict(device) for device in self._initial_devices]

    def poll(self) -> list[dict[str, Any]]:
        with self._lock:
            windows = self._windows_inventory
            if self.windows is not None:
                try:
                    readings = {card["id"]: card for card in self.windows.poll()}
                    windows = [readings.get(card["id"], card) for card in windows]
                except Exception as exc:
                    self._warn_once("Windows GPU polling", exc)
            devices = self._devices(self.nvidia.poll(), self.amd.poll(), windows)
            current = {device["id"]: device for device in devices}
            result = []
            for original in self._initial_devices:
                sample = current.get(original["id"])
                if sample is None:
                    sample = dict(
                        original, memory_used_bytes=None, temperature_c=None,
                        utilization_percent=None, metric_sources={},
                    )
                result.append(dict(sample, index=original["index"]))
            return result

    def shutdown(self) -> None:
        with self._lock:
            self._close_windows()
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
