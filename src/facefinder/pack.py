"""Send many files as one zip that is written while it is sent."""

import io
import logging
import time
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path

log = logging.getLogger(__name__)
PIECE = 32 * 1024 * 1024  # more than any photo: only the videos are read in pieces


class _Sent(io.RawIOBase):
    """What has been written and not sent yet. It cannot go back, so nothing else is in memory."""

    def __init__(self) -> None:
        self._data = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, data: bytes) -> int:
        self._data += data
        return len(data)

    def take(self) -> bytes:
        """Return what was written since the last time."""
        data, self._data = bytes(self._data), bytearray()
        return data


def pack(files: Iterable[tuple[str, Iterable[Path | None]]]) -> Iterator[bytes]:
    """Write a zip while it is sent, with the first copy of each file that can be read."""
    out = _Sent()
    with zipfile.ZipFile(out, "w") as zipped:
        for name, copies in files:
            for path in filter(None, copies):
                try:
                    with path.open("rb") as source:
                        piece = source.read(PIECE)  # if it fails, there is still another copy
                        info = zipfile.ZipInfo(f"{name}{path.suffix.lower()}", _when(path))
                        # Photos do not get smaller, but some phones need them to be deflated
                        info.compress_type = zipfile.ZIP_DEFLATED
                        info._compresslevel = 0
                        with zipped.open(info, "w", force_zip64=len(piece) == PIECE) as entry:
                            while piece:
                                entry.write(piece)
                                yield out.take()
                                piece = source.read(PIECE)
                    break
                except OSError as error:
                    log.warning("Skipped %s: %s", path, error)
            yield out.take()
    yield out.take()


def _when(path: Path) -> tuple[int, ...]:
    """Return the date of a file, for its copy. A zip has none before 1980."""
    return max(time.localtime(path.stat().st_mtime)[:6], (1980, 1, 1, 0, 0, 0))
