"""Build the Windows SmartTaskMonitor executable with PyInstaller."""
from __future__ import annotations

import os
import shutil

import PyInstaller.__main__

APP_NAME = "SmartTaskMonitor"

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
    "win32com", "pythoncom", "pystray", "pystray._win32", "pystray._base",
    "wmi", "pynvml", "PIL", "difflib", "psutil", "tkinter", "tkinter.ttk",
]
for module in hidden_imports:
    options.append(f"--hidden-import={module}")

PyInstaller.__main__.run(options)
