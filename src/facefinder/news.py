"""What each computer of the house already knows, to tell it only what is new.

All that is shared is a list of cards: what it is about, what is said, who said it and when. Of two
about the same, the last one wins: see sync.py. With 100,000 faces the whole list is many megabytes,
and usually only one card has changed. So while the program is open it remembers which ones the
others have, and the first time after opening it they are all told again, in case one was restored.
"""

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

LATER = ("examples", "looks")  # what is long and goes with the cards, only if it has changed


@dataclass
class _Known:
    """What another computer has, by the number of each card."""

    session: str = ""  # it changes when it opens the program again, or begins again to share
    cards: set[int] = field(default_factory=set)
    rest: dict[str, int] = field(default_factory=dict)
    answer: str = ""  # the last answer that it got, or that it was given
    waiting: tuple[str, set[int], dict[str, int]] | None = None  # until it says that it came


def _number(card: list) -> int:
    """Return a number for what a card says. Not with all that it says, as that takes longer."""
    kind, key, value, manual, stamp, origin = card
    # The lists of people are cut for whoever does not know some of them
    text = json.dumps(value, sort_keys=True) if kind in ("families", "saver") else ""
    return hash((kind, key, text, bool(manual), stamp, origin))


class News:
    """Cuts the messages for each computer. The older versions are always told everything."""

    def __init__(self) -> None:
        self.session = uuid.uuid4().hex
        self._known: dict[str, _Known] = {}

    def _of(self, computer: str, session: str) -> _Known:
        known = self._known.get(computer)
        if not known or known.session != session:
            known = self._known[computer] = _Known(session)
        return known

    def forget(self, computer: str) -> None:
        """Tell it everything the next time."""
        self._known.pop(computer, None)

    @staticmethod
    def _cut(known: _Known, message: dict) -> tuple[dict, set[int], dict[str, int]]:
        """Return only what is new, and what that computer will know with it."""
        numbers = [_number(card) for card in message["records"]]
        rest = {
            name: hash(json.dumps(message.get(name), sort_keys=True)) for name in (*LATER, "only")
        }
        # What is only for that computer changes how it keeps the cards that it already has
        everything = known.rest.get("only") != rest["only"]
        cut = message | {
            "records": [
                card for card, number in zip(message["records"], numbers, strict=True)
                if everything or number not in known.cards
            ]
        }  # fmt: skip
        for name in LATER:
            if known.rest.get(name) == rest[name]:
                cut.pop(name, None)
        return cut, set(numbers), rest

    @staticmethod
    def _add(known: _Known, cards: Iterable[int], rest: dict[str, int]) -> None:
        known.cards |= set(cards)
        known.rest |= rest

    # The one that asks

    def ask(self, computer: str, session: str, message: dict) -> tuple[dict, object]:
        """Return what to send, and what to give to 'answered' when there is an answer."""
        if not session:
            return message, None
        known = self._of(computer, session)
        cut, cards, rest = self._cut(known, message)
        return cut | {"session": self.session + message["from"], "got": known.answer}, (
            known,
            cards,
            rest,
        )

    def answered(self, asked: object, answer: dict) -> None:
        """Note that they have what was sent, and what they sent."""
        if asked:
            known, cards, rest = asked
            self._add(known, cards, rest)
            self._add(known, map(_number, answer["records"]), {})
            known.answer = str(answer.get("answer", ""))

    # And the one that answers

    def heard(self, computer: str, message: dict) -> None:
        """Note what somebody has, as it has just told it."""
        if not message.get("session"):
            return
        known = self._of(computer, str(message["session"]))
        if known.waiting and known.waiting[0] == message.get("got"):
            self._add(known, *known.waiting[1:])
        known.waiting = None
        self._add(known, map(_number, message["records"]), {})

    def reply(self, computer: str, message: dict, answer: dict) -> dict:
        """Return the answer to a message, without what that computer has."""
        if not message.get("session"):
            return answer
        known = self._of(computer, str(message["session"]))
        cut, cards, rest = self._cut(known, answer)
        number = uuid.uuid4().hex[:12]
        known.waiting = number, cards, rest
        return cut | {"answer": number}
