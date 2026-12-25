"""The photos that somebody wants to take home. They are only kept until the next morning."""

import logging
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

EMPTY_AT = 6  # o'clock


def is_from_before(moment: float) -> bool:
    """Tell whether something is from before this morning."""
    now = datetime.now()
    morning = now.replace(hour=EMPTY_AT, minute=0, second=0, microsecond=0)
    if morning > now:
        morning -= timedelta(days=1)
    return moment < morning.timestamp()


class Kept:
    """A folder with copies, one for each photo, named after its id."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._lock = threading.Lock()

    def _files(self) -> dict[int, Path]:
        files = (p for p in self._folder.glob("*.*") if p.suffix != ".part")
        return {int(p.stem): p for p in files if p.stem.isdigit()}

    def files(self) -> dict[int, Path]:
        """Return the copies in the order they were kept."""
        return dict(sorted(self._files().items(), key=lambda pair: pair[1].stat().st_ctime))

    def is_old(self) -> bool:
        """Whether what there is comes from before this morning."""
        return any(is_from_before(p.stat().st_mtime) for p in self._files().values())

    def add(self, photo: int, copy: Path, original: Path | None) -> None:
        """Keep a photo. The original replaces the copy later, as its disk may be slow."""
        self._folder.mkdir(parents=True, exist_ok=True)
        target = self._folder / f"{photo}{copy.suffix}"
        shutil.copyfile(copy, target)
        if original and original.suffix.lower() in (".jpg", ".jpeg"):
            threading.Thread(target=self._improve, args=(target, original), daemon=True).start()

    def _improve(self, target: Path, original: Path) -> None:
        partial = target.with_suffix(".part")
        try:
            shutil.copyfile(original, partial)
            while not self._replace(partial, target):
                time.sleep(0.2)
        except OSError as error:
            log.warning("Only the small copy of %s is kept: %s", original, error)
        partial.unlink(missing_ok=True)

    def _replace(self, partial: Path, target: Path) -> bool:
        """Put the original in place of the copy. Windows does not let it while it is being read."""
        with self._lock:
            if target.exists():  # it may have been removed in the meantime
                try:
                    partial.replace(target)
                except PermissionError:
                    return False
        return True

    def remove(self, photo: int) -> None:
        """Stop keeping a photo."""
        with self._lock:
            if path := self._files().get(photo):
                path.unlink(missing_ok=True)

    def empty(self) -> None:
        """Forget them all."""
        for photo in self._files():
            self.remove(photo)
