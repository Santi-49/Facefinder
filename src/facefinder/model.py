"""Runs the neural networks on the graphics card, or on the processor if that fails."""

import ctypes
import hashlib
import importlib.util
import logging
import sys
import threading
import urllib.request
from pathlib import Path

import numpy as np

if sys.platform == "win32":
    # Windows has an old DirectML of its own, which must not be loaded before this one
    try:
        package = Path(importlib.util.find_spec("onnxruntime").origin).parent
        ctypes.WinDLL(str(package / "capi" / "DirectML.dll"))
    except OSError:
        pass

import onnxruntime as ort

log = logging.getLogger(__name__)

GPU = "DmlExecutionProvider"
CPU = "CPUExecutionProvider"


def explain(error: Exception) -> str:
    """Return the message of an error, even when ONNX Runtime could not read it.

    Outside English, Windows writes its messages in an encoding that ONNX Runtime does
    not expect, so what arrives is only a complaint about that encoding.
    """
    if isinstance(error, UnicodeDecodeError):
        return error.object.decode("mbcs" if sys.platform == "win32" else "latin-1", "replace")
    return str(error)


_turn = threading.Lock()  # one file at a time, and never the same one twice
arrived: dict[str, float] = {}  # how much of each file has been downloaded, from 0 to 1


def download(url: str, path: Path, digest: str) -> None:
    """Download a file, if it is the one that is expected, without ever leaving half of it."""
    if path.exists():
        return
    with _turn:
        if not path.exists():
            _download(url, path, digest)


def _download(url: str, path: Path, digest: str) -> None:
    def going(pieces: int, size: int, total: int) -> None:
        arrived[path.name] = min(1.0, pieces * size / total) if total > 0 else 0.0

    log.info("Downloading %s", path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    urllib.request.urlretrieve(url, partial, going)
    with partial.open("rb") as file:
        found = hashlib.file_digest(file, "sha256").hexdigest()
    if found != digest:  # somebody has changed it there, or it was damaged on the way
        partial.unlink()
        raise OSError(f"{path.name} is not the file that was expected")
    partial.replace(path)


class Model:
    """A network that takes one item at a time.

    All its sizes are fixed when it is loaded, which DirectML needs to work well.
    """

    def __init__(self, path: Path, sizes: dict[str, int], sample: np.ndarray, gpu: bool = True):
        self._path, self._sizes = path, sizes
        self._lock = threading.Lock()  # DirectML does not allow two runs at once
        self.problem = ""  # why the graphics card is not used
        self._session = None
        if gpu and GPU in ort.get_available_providers():
            try:
                self._session = self._load(GPU)
                self._check(sample)
            except Exception as error:
                self._give_up(error)
        if self._session is None:
            self._session = self._load(CPU)

    @property
    def uses_gpu(self) -> bool:
        """Whether it runs on the graphics card."""
        return self._session.get_providers()[0] == GPU

    def run(self, item: np.ndarray) -> np.ndarray:
        """Return the last output for one item."""
        with self._lock:
            try:
                return self._run(self._session, item)
            except Exception as error:
                if not self.uses_gpu:
                    raise
                self._give_up(error)  # the card may fail in the middle of the work
                self._session = self._load(CPU)
                return self._run(self._session, item)

    def _load(self, provider: str) -> ort.InferenceSession:
        options = ort.SessionOptions()
        options.log_severity_level = 3
        for name, size in self._sizes.items():
            options.add_free_dimension_override_by_name(name, size)
        if provider == GPU:
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        else:
            # Otherwise its threads keep turning while they wait, and slow down the reading
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        return ort.InferenceSession(str(self._path), options, providers=[provider])

    @staticmethod
    def _run(session: ort.InferenceSession, item: np.ndarray) -> np.ndarray:
        return session.run(None, {session.get_inputs()[0].name: item[None]})[-1][0]

    def _check(self, sample: np.ndarray) -> None:
        """Compare both devices, as some cards give wrong results without any error."""
        ours = self._run(self._session, sample)
        right = self._run(self._load(CPU), sample)
        likeness = float(ours @ right / (np.linalg.norm(ours) * np.linalg.norm(right) + 1e-9))
        if not likeness > 0.99:
            raise RuntimeError(f"La gráfica da resultados incorrectos ({likeness:.2f})")

    def _give_up(self, error: Exception) -> None:
        self.problem = explain(error)
        self._session = None
        log.warning("The graphics card cannot run %s: %s", self._path.name, self.problem)
