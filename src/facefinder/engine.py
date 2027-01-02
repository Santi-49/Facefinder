"""Face detection (YuNet) and recognition (ArcFace), both as ONNX models."""

import threading
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from pillow_heif import register_heif_opener

from .model import Model, download

DETECTOR = "face_detection_yunet_2023mar.onnx"
RECOGNISER = "w600k_r50.onnx"
DETECTOR_URL = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
    f"face_detection_yunet/{DETECTOR}"
)
RECOGNISER_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
ARCHIVE = "buffalo_l.zip"
DIGESTS = {
    DETECTOR: "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ARCHIVE: "80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f",
}
MAX_SIDE = 1600
register_heif_opener()  # so that Pillow opens the photos of an iPhone, here and everywhere else
MIN_FACE = 28
# Where ArcFace expects the eyes, nose and mouth corners in a 112x112 image
TEMPLATE = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
     [41.5493, 92.3655], [70.7299, 92.2041]], np.float32,
)  # fmt: skip


@dataclass
class Face:
    """A detected face: box in pixels of the original photo and aligned crop."""

    box: tuple[int, int, int, int]
    crop: np.ndarray
    second: float | None = None  # when it was seen, in a video


def decode(data: bytes) -> np.ndarray:
    """Turn the contents of a file into an image, the right way up."""
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is not None:
        return image
    try:
        with Image.open(BytesIO(data), formats=["HEIF"]) as photo:
            return np.array(photo.convert("RGB"))[:, :, ::-1].copy()
    except (OSError, SyntaxError) as error:
        raise ValueError("not a readable image") from error


_unpacking = threading.Lock()


def download_models(folder: Path) -> None:
    """Download the models the first time."""
    with _unpacking:
        _download_models(folder)


def _download_models(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    download(DETECTOR_URL, folder / DETECTOR, DIGESTS[DETECTOR])
    if not (folder / RECOGNISER).exists():
        archive = folder / ARCHIVE
        download(RECOGNISER_URL, archive, DIGESTS[ARCHIVE])
        with zipfile.ZipFile(archive) as zipped:
            name = next(n for n in zipped.namelist() if n.endswith(RECOGNISER))
            partial = folder / "recogniser.part"
            partial.write_bytes(zipped.read(name))
            partial.replace(folder / RECOGNISER)
        archive.unlink()


class Detector:
    """Finds the faces in a photo."""

    def __init__(self, models: Path) -> None:
        download(DETECTOR_URL, models / DETECTOR, DIGESTS[DETECTOR])
        self._detector_path = str(models / DETECTOR)
        self._local = threading.local()

    def detect(self, image: np.ndarray) -> list[Face]:
        """Detect the faces in a photo. Safe to call from several threads."""
        height, width = image.shape[:2]
        scale = min(1.0, MAX_SIDE / max(height, width))
        small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if not hasattr(self._local, "detector"):
            self._local.detector = cv2.FaceDetectorYN.create(
                self._detector_path, "", (320, 320), 0.7
            )
        self._local.detector.setInputSize((small.shape[1], small.shape[0]))
        _, rows = self._local.detector.detect(small)
        faces = []
        for row in rows if rows is not None else []:
            if row[2] < MIN_FACE:
                continue
            points = row[4:14].reshape(5, 2)
            matrix, _ = cv2.estimateAffinePartial2D(points, TEMPLATE, method=cv2.LMEDS)
            if matrix is None:
                continue
            x, y, w, h = (int(round(float(v) / scale)) for v in row[:4])
            faces.append(Face((x, y, w, h), cv2.warpAffine(small, matrix, (112, 112))))
        return faces


class Engine(Detector):
    """Finds the faces in a photo and turns them into comparable vectors."""

    def __init__(self, models: Path) -> None:
        download_models(models)
        super().__init__(models)
        sample = np.random.default_rng(0).uniform(-1, 1, (3, 112, 112)).astype(np.float32)
        self.model = Model(models / RECOGNISER, {"None": 1}, sample)

    def embed(self, crops: Iterable[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
        """Turn aligned crops into normalised vectors, one row per face, and their quality.

        The length of a vector before normalising is a good measure of quality: it drops
        when a face is blurred, small, covered or looking away.
        """
        pixels = (crop[..., ::-1].transpose(2, 0, 1).astype(np.float32) for crop in crops)
        vectors = [self.model.run((face - 127.5) / 127.5) for face in pixels]
        if not vectors:
            return np.zeros((0, 512), np.float32), np.zeros(0, np.float32)
        vectors = np.stack(vectors)
        lengths = np.linalg.norm(vectors, axis=1)
        return vectors / lengths[:, None], lengths
