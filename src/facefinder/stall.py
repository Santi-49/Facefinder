"""Notes in the log what the program was doing when it does not answer for some seconds."""

import asyncio
import logging
import sys
import threading
import time
import traceback

log = logging.getLogger(__name__)

LONG = 4.0  # seconds
REST = 60  # between two notes, as they are long
OURS = "facefinder"


def watch(loop: asyncio.AbstractEventLoop) -> None:
    """Look from another thread whether the pages are being answered."""
    threading.Thread(
        target=_look, args=(loop, threading.get_ident()), daemon=True, name="stall"
    ).start()


def _look(loop: asyncio.AbstractEventLoop, main: int) -> None:
    while not loop.is_closed():
        done, since = threading.Event(), time.monotonic()
        try:
            loop.call_soon_threadsafe(done.set)
        except RuntimeError:  # it has just closed
            return
        if done.wait(LONG):
            time.sleep(1)
            continue
        log.warning("The pages wait for this:\n%s", tell(main))
        done.wait()
        log.warning("They have waited for %.0f s", time.monotonic() - since)
        time.sleep(REST)


def tell(main: int) -> str:
    """Return where the pages are and, of the other threads, those that do something of ours."""
    parts = []
    for thread, frame in sys._current_frames().items():
        lines = "".join(traceback.format_stack(frame)[-14:])
        if thread == main:
            parts.insert(0, lines)
        elif OURS in lines and thread != threading.get_ident():
            parts.append(lines)
    return "\n---\n".join(parts[:12])
