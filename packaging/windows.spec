# Reproducible onedir application; only Git-tracked source/resources enter the bundle.
from pathlib import Path
import subprocess
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parent
tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
datas = []
for name in tracked:
    if not name or name.startswith(("tests/", ".github/")) or Path(name).name.startswith(".env"):
        continue
    path = root / name
    if path.is_file():
        datas.append((str(path), str(Path(name).parent)))
hidden = []
for package in [
    "app",
    "data",
    "exchange",
    "execution",
    "research",
    "risk",
    "strategies_v2",
    "trader",
    "validation_core",
    "validation_strategies",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
]:
    hidden += collect_submodules(package)
a = Analysis([str(root / "app/frozen_entry.py")], pathex=[str(root)], datas=datas,
             hiddenimports=hidden, excludes=["pytest", "IPython", "tkinter"], noarchive=False)
# Never ship DLLs accidentally discovered in the build host's tool PATH.
# In particular Poppler's ICU shadows Windows ICU required by Qt 6.12.
a.binaries = [item for item in a.binaries if "WindowsApps" not in item[1]]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="CryptoQuantSystem",
          console=False, icon=str(root / "app/assets/app-icon.ico"), upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="CryptoQuantSystem")
