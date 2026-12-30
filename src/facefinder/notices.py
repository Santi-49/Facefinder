"""What is worth telling whoever is not looking at the program, and when.

Only three things are: what somebody waits for has ended or has failed, somebody has to do
something now, or, seldom, there is something that would make the program work better.
"""

import json
import logging
import secrets
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from inspect import isawaitable

from . import db

log = logging.getLogger(__name__)

OFF = "notices_off"  # in the settings: the groups, and the kinds, that the user does not want
SAID = "notices_said"  # and when each of the ideas was told for the last time
TASKS, IDEAS, MEMORIES = "tasks", "ideas", "memories"
ON = "notices_on"  # in the settings too: the groups that are off until the user wants them
KINDS = {
    IDEAS: {"process": "las fotos sin procesar", "name": "poner nombres", "bring": "los discos"},
    MEMORIES: {"today": "tal día como hoy", "birthday": "los cumpleaños"},
}
FEW = [kind for kinds in KINDS.values() for kind in kinds]  # of which there are only some a day
HOUR, DAY = 3600, 86400
NIGHT = (23, 9)  # from when, and until when, what can wait does
MOST = 2  # ideas and memories a day
KEPT = 30  # notices whose buttons still work


@dataclass(frozen=True)
class Button:
    """What can be done from a notice. Without anything to do, it only takes it away."""

    text: str
    do: Callable[[], Awaitable | object] | None = None


@dataclass(frozen=True)
class Notice:
    """What is said. Pressing it out of its buttons is like pressing the first one."""

    kind: str
    title: str
    text: str
    buttons: tuple[Button, ...]
    minutes: int = 24 * 60  # how long it stays in the list of Windows
    picture: str = ""  # the path of a photo to show in it


def read_off(con: sqlite3.Connection) -> set[str]:
    """Return the groups and the kinds of notices that the user does not want."""
    off = set(db.read_setting(con, OFF, []))
    return off if MEMORIES in db.read_setting(con, ON, []) else off | {MEMORIES}


def set_wanted(con: sqlite3.Connection, name: str, wanted: bool) -> None:
    """Want a group or a kind of notice, or not. Wanting a group brings back all its kinds."""
    if name == MEMORIES:
        _write(con, ON, [MEMORIES] if wanted else [])
    off = set(db.read_setting(con, OFF, []))
    off = off - {name} - set(KINDS.get(name, ())) if wanted else off | {name}
    _write(con, OFF, sorted(off))


def _write(con: sqlite3.Connection, key: str, value: object) -> None:
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))


class Notices:
    """Decides whether something is told, and does what is chosen in it."""

    def __init__(
        self,
        con: sqlite3.Connection,
        show: Callable[[Notice, str], None],
        is_seen: Callable[[], bool],
        come: Callable[[], object] = lambda: None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._con, self._show, self._is_seen, self._now = con, show, is_seen, now
        self._come = come  # opens the program
        self._open: dict[str, Notice] = {}  # by the number that only Windows and we know
        self._kept: dict[str, Notice] = {}  # those of the night

    def _is_night(self) -> bool:
        hour = datetime.fromtimestamp(self._now()).hour
        return hour >= NIGHT[0] or hour < NIGHT[1]

    def tell(self, notice: Notice, urgent: bool = False, every: float = 0) -> None:
        """Tell what has ended, or what has to be done, unless the program is being used.

        At night only what is urgent is told. The rest waits for the morning. What could be true for
        days is told only from time to time.
        """
        said = db.read_setting(self._con, SAID, {})
        late = self._now() - said.get(notice.kind, 0) > every
        if TASKS in read_off(self._con) or self._is_seen() or not late:
            return
        if every:
            _write(self._con, SAID, said | {notice.kind: self._now()})
        if not urgent and self._is_night():
            self._kept[notice.kind] = notice
            return
        self._send(notice)

    def suggest(self, notice: Notice, every: float) -> bool:
        """Tell an idea, if it was not told lately, nor too many today. Return whether it was."""
        if not self.may_suggest(notice.kind, every):
            return False
        said = db.read_setting(self._con, SAID, {}) | {notice.kind: self._now()}
        _write(self._con, SAID, said)

        def never() -> None:
            set_wanted(self._con, notice.kind, False)

        more = (*notice.buttons, Button("No avisar más de esto", never))
        self._send(replace(notice, buttons=more))
        return True

    def may_suggest(self, kind: str, every: float) -> bool:
        """Tell whether it is the moment for an idea, before working it out."""
        group = next(one for one, kinds in KINDS.items() if kind in kinds)
        if self._is_night() or self._is_seen() or read_off(self._con) & {group, kind}:
            return False
        said, now = db.read_setting(self._con, SAID, {}), self._now()
        today = sum(now - said.get(one, 0) < DAY for one in FEW)
        return today < MOST and now - said.get(kind, 0) > every

    def wake(self) -> None:
        """Tell in the morning what has waited, all at once."""
        if not self._kept or self._is_night():
            return
        kept, self._kept = list(self._kept.values()), {}
        if self._is_seen():
            return
        if len(kept) == 1:
            self._send(kept[0])
            return
        text = "\n".join(f"{one.title}." for one in kept)
        self._send(Notice("night", "Esta noche", text, (Button("Abrir Facefinder", self._come),)))

    def _send(self, notice: Notice) -> None:
        ticket = secrets.token_hex(8)
        self._open[ticket] = notice
        while len(self._open) > KEPT:
            self._open.pop(next(iter(self._open)))
        log.info("Notice: %s", notice.kind)
        self._show(notice, ticket)

    async def press(self, ticket: str, number: int) -> bool:
        """Do what a button says, once. Return whether that notice was ours."""
        notice = self._open.pop(ticket, None)
        if not notice or number >= len(notice.buttons):
            return False
        log.info("Notice pressed: %s, %d", notice.kind, number)
        # A button with nothing to do never comes here: the notice itself was pressed
        result = (notice.buttons[number].do or self._come)()
        if isawaitable(result):
            await result
        return True
