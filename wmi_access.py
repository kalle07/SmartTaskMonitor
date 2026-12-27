"""Direct Windows WMI access through pywin32 COM."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator


def initialize_com() -> Any:
    """Initialize COM for the current thread and return the pythoncom module.

    Call :func:`uninitialize_com` once for every successful call.  Using
    ``CoInitialize`` is safe when the thread has already initialized COM with
    a different apartment model; in that case pywin32 leaves the existing
    apartment unchanged.
    """
    import pythoncom

    pythoncom.CoInitialize()
    return pythoncom


def uninitialize_com(pythoncom: Any) -> None:
    """Balance a successful :func:`initialize_com` call."""
    pythoncom.CoUninitialize()


def connect_wmi() -> Any:
    """Return the local ``root\\CIMV2`` WMI services COM object."""
    import win32com.client

    return win32com.client.GetObject("winmgmts:")


@contextmanager
def wmi_session() -> Iterator[Any]:
    """Initialize COM, yield a WMI connection, and release COM afterward."""
    pythoncom = initialize_com()
    try:
        yield connect_wmi()
    finally:
        uninitialize_com(pythoncom)


def exec_query(connection: Any, query: str) -> list[Any]:
    """Execute a WQL query and materialize its results before session cleanup."""
    return list(connection.ExecQuery(query))


def query_wmi(query: str, connection: Any | None = None) -> list[Any]:
    """Run a WQL query, reusing a caller-owned connection when supplied."""
    if connection is not None:
        return exec_query(connection, query)
    with wmi_session() as owned_connection:
        return exec_query(owned_connection, query)
