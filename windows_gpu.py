"""Read Windows GPU counters without vendor tools or a bundled driver."""
from __future__ import annotations

import ctypes as ct
import hashlib
import math
from collections import defaultdict
from collections.abc import Mapping
from ctypes import byref, c_uint32 as UINT, c_uint64 as UINT64
from enum import IntEnum

import win32pdh as pdh

from display_styles import gpu_temperature_available


# Windows SDK d3dkmthk.h. Native C++ layout assertions were used to validate
# these definitions against the SDK structures targeted by this application.
class _QueryType(IntEnum):
    GETSEGMENTSIZE = 3
    ADAPTERADDRESS = 6
    PHYSICALADAPTERCOUNT = 30
    PHYSICALADAPTERDEVICEIDS = 31
    PHYSICALADAPTERPNPKEY = 41
    GETSEGMENTGROUPSIZE = 42
    ADAPTERPERFDATA = 62
    DRIVER_DESCRIPTION = 65


class _Adapter(ct.Structure):
    _fields_ = [
        ("handle", UINT), ("low", UINT), ("high", UINT),
        ("sources", UINT), ("precise_present", UINT),
    ]


class _EnumAdapters(ct.Structure):
    _fields_ = [("count", UINT), ("adapters", ct.POINTER(_Adapter))]


class _Query(ct.Structure):
    _fields_ = [
        ("handle", UINT), ("kind", UINT), ("data", ct.c_void_p), ("size", UINT),
    ]


class _DeviceIds(ct.Structure):
    _fields_ = [
        ("physical_index", UINT), ("vendor", UINT), ("device", UINT),
        ("subvendor", UINT), ("subsystem", UINT), ("revision", UINT), ("bus", UINT),
    ]


class _Address(ct.Structure):
    _fields_ = [("bus", UINT), ("device", UINT), ("function", UINT)]


class _PnpKey(ct.Structure):
    _fields_ = [
        ("physical_index", UINT), ("key_type", UINT),
        ("dest", ct.POINTER(ct.c_wchar)), ("length", ct.POINTER(UINT)),
    ]


class _Memory(ct.Structure):
    _fields_ = [("video", UINT64), ("system", UINT64), ("shared", UINT64)]


class _SegmentGroups(ct.Structure):
    _fields_ = [
        ("physical_index", UINT), ("legacy", _Memory), ("local", UINT64),
        ("nonlocal_bytes", UINT64), ("nonbudget", UINT64),
    ]


class _PerfData(ct.Structure):
    _fields_ = [
        ("physical_index", UINT), ("frequencies", UINT64 * 3),
        ("memory_bandwidth", UINT64), ("pcie_bandwidth", UINT64),
        ("fan", UINT), ("power", UINT), ("temperature", UINT), ("override", ct.c_ubyte),
    ]


_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800
if hasattr(ct, "WinDLL"):
    _GDI = ct.WinDLL("gdi32.dll", winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
    _GDI.D3DKMTEnumAdapters2.argtypes = [ct.POINTER(_EnumAdapters)]
    _GDI.D3DKMTQueryAdapterInfo.argtypes = [ct.POINTER(_Query)]
    _GDI.D3DKMTCloseAdapter.argtypes = [ct.POINTER(UINT)]
else:  # Keep imports/test discovery safe on non-Windows development hosts.
    _GDI = None

_VENDORS = {0x1002: "amd", 0x8086: "intel"}
_PNP_KEY_HARDWARE = 1
_COUNTERS = {
    "load": r"\GPU Engine(*)\Utilization Percentage",
    "dedicated": r"\GPU Adapter Memory(*)\Dedicated Usage",
    "shared": r"\GPU Adapter Memory(*)\Shared Usage",
}


def _read(handle: int, kind: _QueryType, data: ct.Structure) -> bool:
    if _GDI is None:
        return False
    request = _Query(handle, int(kind), ct.addressof(data), ct.sizeof(data))
    return _GDI.D3DKMTQueryAdapterInfo(byref(request)) == 0


def _identity(
    handle: int, physical: int, count: int,
    vendor: str, luid_high: int, luid_low: int,
) -> tuple[str, str | None, str | None]:
    # D3DKMT_ADAPTERADDRESS exposes bus/device/function but not a PCI domain.
    # Never invent a domain; PnP identity remains the stable unique key.
    address = _Address()
    pci = None
    if count == 1 and _read(handle, _QueryType.ADAPTERADDRESS, address):
        pci = f"{address.bus:02x}:{address.device:02x}.{address.function:x}"

    dest = ct.create_unicode_buffer(4096)
    length = UINT(ct.sizeof(dest))
    key = _PnpKey(physical, _PNP_KEY_HARDWARE, dest, ct.pointer(length))
    if _read(handle, _QueryType.PHYSICALADAPTERPNPKEY, key) and dest.value:
        digest = hashlib.sha256(dest.value.casefold().encode()).hexdigest()[:24]
        return f"{vendor}-pnp-{digest}", pci, None
    # The D3DKMT adapter address has no PCI domain field. A partial PCI
    # address is unsafe as a persistent identifier across PCI segments. Use
    # the adapter LUID for a collision-free fallback and keep PCI as metadata.
    luid_id = f"{vendor}-luid-{luid_high:08x}-{luid_low:08x}-phys-{physical}"
    return luid_id, pci, None


def _memory(handle: int, physical: int = 0) -> tuple[str, int | None]:
    groups = _SegmentGroups(physical)
    if _read(handle, _QueryType.GETSEGMENTGROUPSIZE, groups):
        memory = groups.legacy
        # Unified memory has no non-local segment. Show shared usage against
        # its shared limit, never against a small firmware reserve.
        if groups.local and not groups.nonlocal_bytes and memory.shared:
            return "shared", int(memory.shared)
    else:
        memory = _Memory()
        if physical or not _read(handle, _QueryType.GETSEGMENTSIZE, memory):
            return "unknown", None
    if memory.video or memory.system:
        return "dedicated", int(memory.video + memory.system)
    if memory.shared:
        return "shared", int(memory.shared)
    return "unknown", None


def _temperature(handle: int, physical: int = 0) -> float | None:
    data = _PerfData(physical)
    if _read(handle, _QueryType.ADAPTERPERFDATA, data) and 0 < data.temperature <= 1500:
        return data.temperature / 10.0
    return None


def _busiest_engine(values: Mapping[str, float], instance: str) -> float | None:
    # Sum per-process values for the same engine, then choose the busiest one.
    # Summing distinct engines would double-count parallel workloads.
    totals: dict[str, float] = defaultdict(float)
    marker = f"_{instance}_eng_"
    for name, value in values.items():
        _, found, suffix = name.lower().partition(marker)
        engine_id = suffix.split("_", 1)[0]
        if found and engine_id.isdecimal() and math.isfinite(value) and value >= 0:
            totals[engine_id] += value
    return min(100.0, max(totals.values())) if totals else None


class WindowsGpuProvider:
    def __init__(self) -> None:
        self.adapters: dict[tuple[int, int], tuple[str, dict]] = {}
        self.query = None
        self.counters = {}
        self._warnings: set[str] = set()
        # A missing/zero temperature is treated as an unsupported sensor for
        # this adapter for the remainder of the session. Avoid querying it on
        # every two-second monitoring cycle.
        self._temperature_disabled: set[tuple[int, int]] = set()

    def _warn_once(self, key: str, exc: Exception) -> None:
        if key not in self._warnings:
            self._warnings.add(key)
            print(f"[WARN] Windows GPU {key} unavailable: {exc}")

    def precheck(self) -> list[dict]:
        if _GDI is None:
            raise OSError("Windows GPU monitoring is only available on Windows")
        if self.adapters:
            return [dict(info) for _, info in self.adapters.values()]

        inventory = _EnumAdapters()
        # The first and second enumeration calls are both expected to return
        # success on the supported Windows interface; do not reinterpret a
        # successful result as a buffer-size error.
        if _GDI.D3DKMTEnumAdapters2(byref(inventory)) or not inventory.count:
            return []
        adapters = (_Adapter * inventory.count)()
        inventory.adapters = adapters
        if _GDI.D3DKMTEnumAdapters2(byref(inventory)):
            return []

        indices: dict[str, int] = defaultdict(int)
        retained: set[int] = set()
        identities: set[str] = set()
        try:
            for adapter in adapters[:inventory.count]:
                handle = int(adapter.handle)
                count = UINT()
                if not _read(handle, _QueryType.PHYSICALADAPTERCOUNT, count) or not count.value:
                    count.value = 1
                description = None
                for physical in range(count.value):
                    ids = _DeviceIds(physical)
                    if not _read(handle, _QueryType.PHYSICALADAPTERDEVICEIDS, ids):
                        continue
                    vendor = _VENDORS.get(ids.vendor)
                    if not vendor:
                        continue
                    if description is None:
                        description = ct.create_unicode_buffer(4096)
                        _read(handle, _QueryType.DRIVER_DESCRIPTION, description)
                    index = indices[vendor]
                    identity, pci, domain = _identity(
                        handle, physical, count.value, vendor,
                        int(adapter.high), int(adapter.low),
                    )
                    if identity in identities:
                        continue
                    kind, total = _memory(handle, physical)
                    instance = (
                        f"luid_0x{adapter.high:08x}_0x{adapter.low:08x}_phys_{physical}"
                    )
                    self.adapters[handle, physical] = (instance, {
                        "id": identity,
                        "vendor": vendor,
                        "index": index,
                        "pci_bus": pci,
                        "pci_domain": domain,
                        "backend": "WDDM",
                        "name": description.value or f"{vendor.upper()} GPU {index}",
                        "memory_kind": kind,
                        "memory_total_bytes": total,
                        "memory_used_bytes": None,
                        "utilization_percent": None,
                        "temperature_c": None,
                        "temperature_limit_c": None,
                        "metric_sources": {},
                    })
                    identities.add(identity)
                    retained.add(handle)
                    indices[vendor] += 1
        finally:
            for adapter in adapters[:inventory.count]:
                if int(adapter.handle) not in retained:
                    _GDI.D3DKMTCloseAdapter(byref(UINT(adapter.handle)))

        if self.adapters:
            try:
                self.query = pdh.OpenQuery()
                for key, path in _COUNTERS.items():
                    try:
                        self.counters[key] = pdh.AddEnglishCounter(self.query, path)
                    except (pdh.error, AttributeError) as exc:
                        self._warn_once(key, exc)
                pdh.CollectQueryData(self.query)
            except pdh.error as exc:
                self._warn_once("setup", exc)
        return [dict(info) for _, info in self.adapters.values()]

    def poll(self) -> list[dict]:
        samples: dict[str, dict[str, float]] = {}
        if self.query is not None:
            try:
                pdh.CollectQueryData(self.query)
                for key, counter in self.counters.items():
                    try:
                        values = pdh.GetFormattedCounterArray(
                            counter, pdh.PDH_FMT_DOUBLE
                        )
                        if not isinstance(values, Mapping):
                            raise TypeError("Expected a pywin32 counter dictionary")
                        samples[key] = {
                            name.casefold(): float(value)
                            for name, value in values.items()
                            if isinstance(name, str)
                            and isinstance(value, (int, float))
                            and math.isfinite(value)
                            and value >= 0
                        }
                    except (pdh.error, TypeError, AttributeError) as exc:
                        self._warn_once(key, exc)
            except pdh.error as exc:
                self._warn_once("sampling", exc)

        devices = []
        for (handle, physical), (instance, info) in self.adapters.items():
            memory = samples.get(info["memory_kind"], {})
            used = memory.get(instance.casefold())
            adapter_key = (handle, physical)
            temperature = None
            if adapter_key not in self._temperature_disabled:
                try:
                    temperature = _temperature(handle, physical)
                except OSError as exc:
                    self._warn_once("temperature", exc)
                if not gpu_temperature_available(temperature):
                    self._temperature_disabled.add(adapter_key)
                    temperature = None
            sources = {}
            if used is not None:
                sources["memory"] = "WDDM"
            utilization = _busiest_engine(samples.get("load", {}), instance)
            if utilization is not None:
                sources["utilization"] = "WDDM"
            if temperature is not None:
                sources["temperature"] = "WDDM"
            devices.append(dict(
                info,
                memory_used_bytes=int(used) if used is not None else None,
                utilization_percent=utilization,
                temperature_c=temperature,
                metric_sources=sources,
            ))
        return devices

    def shutdown(self) -> None:
        if _GDI is not None:
            for handle in {handle for handle, _ in self.adapters}:
                try:
                    _GDI.D3DKMTCloseAdapter(byref(UINT(handle)))
                except OSError as exc:
                    self._warn_once("adapter cleanup", exc)
        self.adapters.clear()
        if self.query is not None:
            query, self.query = self.query, None
            self.counters.clear()
            try:
                pdh.CloseQuery(query)
            except pdh.error as exc:
                self._warn_once("PDH cleanup", exc)
