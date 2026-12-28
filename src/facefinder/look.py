"""Describe what is seen in a photo so that it can be found with words (SigLIP 2)."""

from pathlib import Path

import cv2
import numpy as np
from tokenizers import Tokenizer

from .model import Model, download

# Always the same version of them, whatever is published there later
SOURCE = (
    "https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/resolve/"
    "dedd1e35000301332db9d8d769b3c0f9d5af72ad/"
)
VISION, TEXT, TOKENS = "siglip2_vision.onnx", "siglip2_text.onnx", "siglip2_tokenizer.json"
DIGESTS = {
    VISION: "c0573e3f4140c3a7c4e9cc5912bd6b26a033b46a6a8e8af26cbea262b163bcad",
    TEXT: "3a0603d3a00c05a80a6ded4743c16aaac7b1e62cdcc7e362e7ce418659b96400",
    TOKENS: "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322",
}
SIDE = 224
LENGTH = 64
# Averaging a few ways of saying it is more reliable than a bare word
PHRASES = ("{}", "una foto de {}", "this is a photo of {}.")


def shrink_view(image: np.ndarray) -> np.ndarray:
    """Reduce a photo to what the network sees."""
    return cv2.resize(image, (SIDE, SIDE), interpolation=cv2.INTER_AREA)


def _unit(vector: np.ndarray) -> np.ndarray:
    return (vector / np.linalg.norm(vector)).astype(np.float32)


def download_vision(models: Path) -> None:
    """Download what describes the photos, the first time."""
    download(SOURCE + "onnx/vision_model.onnx", models / VISION, DIGESTS[VISION])


def download_words(models: Path) -> None:
    """Download what understands the words, the first time."""
    download(SOURCE + "tokenizer.json", models / TOKENS, DIGESTS[TOKENS])
    download(SOURCE + "onnx/text_model_int8.onnx", models / TEXT, DIGESTS[TEXT])


class Looker:
    """Turns photos into vectors that can be compared with those of a text."""

    def __init__(self, models: Path) -> None:
        download_vision(models)
        sizes = {"batch_size": 1, "num_channels": 3, "height": SIDE, "width": SIDE}
        sample = np.random.default_rng(0).uniform(-1, 1, (3, SIDE, SIDE)).astype(np.float32)
        self.model = Model(models / VISION, sizes, sample)

    def describe(self, view: np.ndarray) -> np.ndarray:
        """Describe a view made by shrink_view."""
        pixels = view[..., ::-1].transpose(2, 0, 1).astype(np.float32) / 127.5 - 1
        return _unit(self.model.run(pixels))


class Words:
    """Turns a text into a vector that can be compared with those of the photos."""

    def __init__(self, models: Path) -> None:
        download_words(models)
        self._tokens = Tokenizer.from_file(str(models / TOKENS)).compile()
        sizes = {"batch_size": 1, "sequence_length": LENGTH}
        self._model = Model(models / TEXT, sizes, np.zeros(LENGTH, np.int64), gpu=False)

    def describe(self, text: str) -> np.ndarray:
        """Describe what a text talks about, in any language."""
        total = np.zeros(768, np.float32)
        for phrase in PHRASES:
            ids = self._tokens.encode(phrase.format(text).lower()).ids[:LENGTH]
            total += _unit(self._model.run(np.array(ids + [0] * (LENGTH - len(ids)), np.int64)))
        return _unit(total)
