# How PyInstaller builds Facefinder.exe: see build_exe.bat
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

STATIC = Path(SPECPATH).parent / "src" / "facefinder" / "static"

found = Analysis(
    ["facefinder_exe.py"],
    pathex=[str(Path(SPECPATH).parent / "src")],
    datas=[
        *collect_data_files("nicegui"),
        *copy_metadata("facefinder"),  # to know its version
        (str(STATIC), "facefinder/static"),
    ],
    excludes=["tkinter", "matplotlib", "pytest", "PIL._avif"],
)
# What is never used: OpenCV only sees pictures here, as the videos are read with PyAV
UNUSED = ("opencv_videoio_ffmpeg", "_avif.")
found.binaries = [file for file in found.binaries if not any(name in file[0] for name in UNUSED)]
program = EXE(
    PYZ(found.pure),
    found.scripts,
    exclude_binaries=True,
    name="Facefinder",
    icon=str(STATIC / "facefinder.ico"),
    console=False,
)
COLLECT(program, found.binaries, found.datas, name="Facefinder")
