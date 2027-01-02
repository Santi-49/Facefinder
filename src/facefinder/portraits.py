"""Look at the faces that could be somebody's portrait, to choose one where they look well."""

import logging
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from . import db
from .engine import Detector
from .media import GREY, Media
from .model import Model, download

log = logging.getLogger(__name__)

SMILE, EYES = "facial_expression_recognition_mobilefacenet_2022july.onnx", "ocec_m.onnx"
SMILE_URL = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
    f"facial_expression_recognition/{SMILE}"
)
EYES_URL = f"https://github.com/PINTO0309/OCEC/releases/download/onnx/{EYES}"
DIGESTS = {
    SMILE: "4f61307602fc089ce20488a31d4e4614e3c9753a7d6c41578c854858b183e1a9",
    EYES: "810cf02f9c5a933fde688285aaf4548be0355092bcacbf3ee256ccfd01df6f6e",
}
HAPPY = 3  # its place among the seven expressions
EYE_PLACES = (38, 74), 52  # where they are across, and down, in the aligned face
BLURRED, SHARP = 4.0, 12.0  # how much detail there is in a face
ROUNDS = 5  # those that turn out to be cut leave their place to others
BATCH = 40  # faces saved at once


def cut_share(image: np.ndarray) -> float:
    """Return how much of the picture of a face is the grey beyond the edge of its photo."""
    inside = np.abs(image.astype(np.int16) - GREY).max(axis=2) > 6  # JPEG changes it a little
    if not inside.any():
        return 1.0
    return float(1 - min(inside.any(axis=0).mean(), inside.any(axis=1).mean()))


def sharpness(face: np.ndarray) -> float:
    """Return from 0, blurred, to 1."""
    detail = cv2.Laplacian(cv2.cvtColor(face, cv2.COLOR_BGR2GRAY), cv2.CV_32F)[16:96, 16:96].std()
    return float(np.clip((detail - BLURRED) / (SHARP - BLURRED), 0, 1))


class Judge:
    """Tells how well somebody looks in the small picture of their face."""

    def __init__(self, models: Path) -> None:
        for name, url in ((SMILE, SMILE_URL), (EYES, EYES_URL)):
            download(url, models / name, DIGESTS[name])
        self._detector = Detector(models)
        self._smile = Model(models / SMILE, {}, np.zeros((3, 112, 112), np.float32), gpu=False)
        self._eyes = Model(models / EYES, {}, np.zeros((3, 24, 40), np.float32), gpu=False)

    def rate(self, image: np.ndarray) -> float:
        """Return from 0 to 1: smiling, with the eyes open, and sharp."""
        middle = np.array(image.shape[1::-1]) / 2
        faces = self._detector.detect(image)
        if not faces:
            return 0.0

        def distance(box: tuple[int, int, int, int]) -> float:
            return float(np.linalg.norm(np.array(box[:2]) + np.array(box[2:]) / 2 - middle))

        face = min(faces, key=lambda face: distance(face.box)).crop
        pixels = face[..., ::-1].astype(np.float32)
        moods = np.exp(self._smile.run((pixels.transpose(2, 0, 1) - 127.5) / 127.5))
        across, down = EYE_PLACES
        eyes = [
            cv2.resize(pixels[down - 8 : down + 8, x - 16 : x + 16] / 255, (40, 24)) for x in across
        ]
        is_open = np.mean([self._eyes.run(eye.transpose(2, 0, 1)).item() for eye in eyes])
        smile = moods[HAPPY] / moods.sum()
        # A smile is worth half with the eyes closed
        return float(0.2 * smile * (1 + is_open) + 0.3 * is_open + 0.3 * sharpness(face))


def rate_faces(
    con: sqlite3.Connection,
    media: Media,
    load: Callable[[], Judge],
    stop: threading.Event,
    going: Callable[[float], None] = lambda share: None,
) -> None:
    """Rate the best faces of everyone that have not been rated yet.

    It only reads the small pictures that are kept here, never the photos.
    """
    judge, missing = None, set()
    for turn in range(ROUNDS):
        faces = [face for face in db.unrated_faces(con) if face not in missing]
        if not faces:
            return
        for i in range(0, len(faces), BATCH):
            rated = []
            for face in faces[i : i + BATCH]:
                if stop.is_set():
                    return
                path = media.path("face", face)
                image = cv2.imdecode(np.fromfile(path, np.uint8), 1) if path.exists() else None
                if image is None:
                    missing.add(face)
                    continue
                judge = judge or load()
                rated.append((face, cut_share(image), judge.rate(image)))
            db.save_ratings(con, rated)
            going((turn + min(1, (i + BATCH) / len(faces))) / ROUNDS)
