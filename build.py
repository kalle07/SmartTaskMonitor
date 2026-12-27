"""Build the Windows SmartTaskMonitor executable with PyInstaller."""
from __future__ import annotations

import os
import shutil

import PyInstaller.__main__

APP_NAME = "SmartTaskMonitor_by_Sevenof9"

for folder in ("build", "dist", "__pycache__"):
    if os.path.exists(folder):
        shutil.rmtree(folder)

options = [
    "main.py",
    f"--name={APP_NAME}",
    "--onefile",
    "--noconsole",
    "--windowed",
    "--clean",
    "--log-level=WARN",
    "--add-data=DePixelSchmal.otf;.",
]

hidden_imports = [
    "win32com", "win32com.client", "pythoncom", "wmi_access",
    "pystray", "pystray._win32", "pystray._base", "pynvml", "PIL",
    "difflib", "psutil", "tkinter", "tkinter.ttk", "windows_gpu", "win32pdh",
]
for module in hidden_imports:
    options.append(f"--hidden-import={module}")

PyInstaller.__main__.run(options)
