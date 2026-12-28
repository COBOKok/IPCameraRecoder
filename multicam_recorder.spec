# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: сборка dist/MultiCamRecorder/MultiCamRecorder.exe (Windows x64)."""
from pathlib import Path

root = Path(SPECPATH)

datas = [
    (str(root / "ffmpeg" / "ffmpeg.exe"), "ffmpeg"),
    (str(root / "assets" / "icon.ico"), "assets"),
    (str(root / "assets" / "icon.png"), "assets"),
    (str(root / "assets" / "check.png"), "assets"),
    (str(root / "assets" / "arrow_up.png"), "assets"),
    (str(root / "assets" / "arrow_down.png"), "assets"),
]

a = Analysis(
    [str(root / "run_multicam.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "PIL",
        "imageio_ffmpeg",
        "imageio",
        "matplotlib",
        "pytest",
        "camera_app",
    ],
    noarchive=False,
    optimize=0,
)

# В установленном cv2 используется только одна DLL видео-ввода OpenCV.
a.binaries = [
    b for b in a.binaries if "opencv_videoio_ffmpeg510" not in Path(b[0]).name
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MultiCamRecorder",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(root / "assets" / "icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MultiCamRecorder",
)
