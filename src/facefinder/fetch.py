"""Download the models as soon as the program is opened, so that nothing has to wait later."""

import logging
import threading
from pathlib import Path

from .engine import ARCHIVE, DETECTOR, RECOGNISER, download_models
from .look import TEXT, TOKENS, VISION, download_vision, download_words
from .model import arrived

log = logging.getLogger(__name__)

SOON = 60  # seconds until it tries again without internet
# The file that is kept, the one that is downloaded, and about how many MB it is
FILES = (
    (DETECTOR, DETECTOR, 1),
    (RECOGNISER, ARCHIVE, 289),
    (VISION, VISION, 372),
    (TOKENS, TOKENS, 34),
    (TEXT, TEXT, 283),
)


class Fetcher:
    """Downloads what is missing, first what recognises the faces."""

    def __init__(self, models: Path) -> None:
        self._models = models
        self.failed = False
        self.ended = self.share == 1

    @property
    def share(self) -> float:
        """Return how much has been downloaded, from 0 to 1."""
        done = sum(
            size * (1 if (self._models / kept).exists() else arrived.get(name, 0))
            for kept, name, size in FILES
        )
        return done / sum(size for *_, size in FILES)

    @property
    def text(self) -> str:
        """Return what to say to the user, or nothing if it has ended."""
        if self.ended:
            return ""
        if self.failed:
            return "Falta descargar el reconocimiento. Sigue solo cuando haya internet."
        return f"Descargando el reconocimiento, {self.share * 100:.0f} %. Solo pasa una vez."

    def start(self) -> None:
        """Start, without stopping the program."""
        if not self.ended:
            threading.Thread(target=self._fetch, daemon=True).start()

    def _fetch(self) -> None:
        wait = threading.Event()
        while not self.ended:
            try:
                for step in (download_models, download_vision, download_words):
                    step(self._models)
                self.ended = True
            except OSError as error:
                log.info("The models could not be downloaded: %s", error)
                self.failed = True
                wait.wait(SOON)
                self.failed = False
