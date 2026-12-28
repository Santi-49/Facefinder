# How PyInstaller builds Facefinder.exe: see build_exe.bat
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

sys.path.insert(0, SPECPATH)
from licences import write  # noqa: E402

STATIC = Path(SPECPATH).parent / "src" / "facefinder" / "static"

found = Analysis(
    ["facefinder_exe.py"],
    pathex=[str(Path(SPECPATH).parent / "src")],
    datas=[
        *collect_data_files("nicegui"),
        *copy_metadata("facefinder"),  # to know its version
        (str(STATIC), "facefinder/static"),
        (str(write(Path(SPECPATH).parent / "build" / "LICENCIAS.txt")), "."),
    ],
    excludes=["tkinter", "matplotlib", "pytest", "PIL._avif"],
)
# What is never used: OpenCV only sees pictures here, as the videos are read with PyAV
UNUSED = ("opencv_videoio_ffmpeg", "_avif.")
found.binaries = [file for file in found.binaries if not any(name in file[0] for name in UNUSED)]
# Nor twice what already comes in the folder of its library, which is where it is looked for
theirs = {Path(name).name for name, *_ in found.binaries if Path(name).parent.suffix == ".libs"}
found.binaries = [file for file in found.binaries if file[0] not in theirs]
program = EXE(
    PYZ(found.pure),
    found.scripts,
    exclude_binaries=True,
    name="Facefinder",
    icon=str(STATIC / "facefinder.ico"),
    console=False,
)
COLLECT(program, found.binaries, found.datas, name="Facefinder")
