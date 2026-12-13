"""Build the stand-alone Windows app: dist/BCI-Bridge.exe (no Python needed on the user's computer).

    python -m venv build-env                 # a CLEAN environment: PyInstaller bundles everything installed,
    build-env\Scripts\pip install -e ".[dev]"     # so building from the training environment would pull in PyTorch
    build-env\Scripts\python packaging/build_exe.py

Publish the .exe (e.g. as a GitHub release asset) and set BCI_BRIDGE_DOWNLOAD_URL on the website so the
"Use your own EEG" page links to it.
"""
from pathlib import Path

import PyInstaller.__main__

HERE = Path(__file__).resolve().parent

PyInstaller.__main__.run([
    str(HERE / "bci_bridge_app.py"),
    "--name", "BCI-Bridge",
    "--onefile",
    "--windowed",                      # a window app; command-line use is via `pip install` + `bci-bridge`
    "--collect-all", "pylsl",          # includes the LSL library (lsl.dll)
    "--icon", str(HERE.parent / "branding" / "icon.ico"),
    "--add-data", f"{HERE.parent / 'src' / 'bci_bridge' / 'assets'};bci_bridge/assets",   # window icon
    "--distpath", str(HERE.parent / "dist"),
    "--workpath", str(HERE.parent / "build"),
    "--specpath", str(HERE.parent / "build"),
    "--noconfirm",
])
