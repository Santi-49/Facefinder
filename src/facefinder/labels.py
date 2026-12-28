"""The labels of the trips: a few words that tell one from another, such as 'Nieve' or 'Mar'.

They come from what is seen in the photos. The user can change them, and then theirs are the only
ones of that trip.
"""

import json
import logging
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

import numpy as np

from .db import from_blobs, join, read_setting
from .trips import Trip, find_again

log = logging.getLogger(__name__)

FILE = Path(__file__).with_name("static") / "labels.npz"  # see tools/make_labels.py
# What each one looks like, in the two languages in which the model understands best
LABELS = {
    "Mar": ("a sandy beach with the sea", "una playa"),
    "Montaña": ("mountains, a hike in the mountains", "montañas"),
    "Nieve": ("snow, a snowy landscape", "un paisaje nevado"),
    "Esquí": ("skiing on a ski slope", "gente esquiando"),
    "Globos": ("hot air balloons", "globos aerostáticos"),
    "Piscina": ("a swimming pool", "una piscina"),
    "Lago": ("a lake", "un lago"),
    "Río": ("a river", "un río"),
    "Cascada": ("a waterfall", "una cascada"),
    "Bosque": ("a forest", "un bosque"),
    "Desierto": ("desert sand dunes", "dunas del desierto"),
    "Barco": ("on a boat, a boat trip", "un paseo en barco"),
    "Camping": ("camping tents, a campsite", "una tienda de campaña"),
    "Boda": ("a wedding, bride and groom", "una boda"),
    "Cumpleaños": ("a birthday cake with candles", "una tarta de cumpleaños con velas"),
    "Navidad": ("a Christmas tree, Christmas lights", "un árbol de Navidad"),
    "Animales": ("wild animals in a zoo or safari", "animales salvajes en un zoo"),
    "Acuario": ("fish in an aquarium", "peces en un acuario"),
    "Parque de atracciones": (
        "a roller coaster, an amusement park",
        "un parque de atracciones",
    ),
    "Museo": ("paintings in a museum", "un museo con cuadros y esculturas"),
    "Castillo": ("a medieval castle", "un castillo"),
    "Catedral": ("a cathedral, a church", "una catedral"),
    "Ruinas": ("ancient ruins", "ruinas antiguas"),
    "Rascacielos": ("skyscrapers, a city skyline", "rascacielos"),
    "Fuegos artificiales": ("fireworks at night", "fuegos artificiales"),
    "Concierto": ("a concert, a band on stage", "un concierto en un escenario"),
    "Bicicleta": ("people riding bicycles", "gente montando en bicicleta"),
    "Caballos": ("people riding horses", "gente montando a caballo"),
    "Buceo": ("scuba diving, underwater", "buceo bajo el agua"),
    "Surf": ("surfing a wave", "gente haciendo surf"),
    "Volcán": ("a volcano", "un volcán"),
    "Cueva": ("a cave with stalactites", "una cueva con estalactitas"),
    "Viñedos": ("a vineyard", "viñedos"),
}
KINDS = ("Viaje", "Escapada", "Quedada familiar")  # what it was: see Trip.kind
# What is in any trip. A photo that is more like these has no label
ORDINARY = (
    "people posing for a photo", "a portrait of a man", "a portrait of a woman",
    "a blurry dark photo", "a room in a house", "food on a table", "a street in a city", "a car",
    "a dog", "a document or a screen", "a garden", "a black and white photo", "children playing",
    "a building", "una persona", "people eating at a restaurant",
)  # fmt: skip
LANDSCAPES = (
    "Mar", "Montaña", "Nieve", "Lago", "Río", "Cascada", "Bosque", "Desierto", "Volcán", "Viñedos",
)  # fmt: skip
CLEAR = 2.4  # how much more than usual a photo is like a label. Measured with other photos
BEST = 2  # labels that a photo can have
MOST = 3  # labels of a trip, one of them what it was. The user can give it more
SHARE = 0.08  # of the photos of a trip
LEAST = 3  # photos
LIFT = 2  # times more than in the rest of the library: else, it does not tell it from others
PIECE = 4000  # vectors read at once
KEPT = "trip_labels"  # in the settings, those that the user has changed
NAMES = "label_names"  # the same: how the user calls some of ours


def _recognise(vectors: np.ndarray) -> np.ndarray:
    """Tell which labels each photo has."""
    with np.load(FILE) as known:
        like = (vectors @ known["vectors"].astype(np.float32).T - known["usual"]) / known["spread"]
    like -= like.mean(axis=1, keepdims=True)  # some photos are a bit like everything
    order = (-like).argsort(axis=1).argsort(axis=1)
    return ((like > CLEAR) & (order < BEST))[:, : len(LABELS)]


class Labels:
    """Keeps which labels each photo has, until there are more photos."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._version: tuple = ()
        self._photos: dict[int, set[int]] = {}
        self._landscapes: set[int] = set()
        self._looking = threading.Event()

    def _look(self, con: sqlite3.Connection) -> dict[int, set[int]]:
        version = con.execute("SELECT COUNT(*), MAX(rowid) FROM looks").fetchone()
        with self._lock:
            if version != self._version:
                found: dict[int, set[int]] = {}
                rows = con.execute("SELECT photo_id, vector FROM looks")
                while some := rows.fetchmany(PIECE):
                    hits = _recognise(from_blobs([vector for _, vector in some], 768))
                    for (photo, _), row in zip(some, hits, strict=True):
                        found.setdefault(photo, set()).update(np.flatnonzero(row).tolist())
                wanted = {i for i, label in enumerate(LABELS) if label in LANDSCAPES}
                self._landscapes = {photo for photo, some in found.items() if some & wanted}
                self._photos, self._version = found, version
            return self._photos

    def landscapes(self, con: sqlite3.Connection) -> set[int]:
        """Return the photos of a landscape among those that are already known.

        To know all of them takes seconds, so it goes on apart, and the next time they are there.
        """
        version = con.execute("SELECT COUNT(*), MAX(rowid) FROM looks").fetchone()
        if version != self._version and version[0] <= PIECE:
            self._look(con)  # it is at once
        elif version != self._version and not self._looking.is_set():
            self._looking.set()
            database = Path(con.execute("PRAGMA database_list").fetchone()[2])
            threading.Thread(target=self._look_apart, args=(database,), daemon=True).start()
        return self._landscapes

    def _look_apart(self, database: Path) -> None:
        con = join(database)
        try:
            self._look(con)
        except sqlite3.Error as error:  # it will be tried again
            log.info("The landscapes could not be looked for: %s", error)
        finally:
            con.close()
            self._looking.clear()

    def of(self, con: sqlite3.Connection, trips: Sequence[Trip]) -> dict[str, list[str]]:
        """Return the labels of each trip, by its key."""
        photos, names = self._look(con), list(LABELS)
        every = Counter(label for some in photos.values() for label in some)
        labels = {}
        for trip in trips:
            seen = [photos[photo] for photo in trip.photos if photo in photos]
            times = Counter(label for some in seen for label in some)
            worth = {
                label: many * np.log(lift)
                for label, many in times.items()
                if many >= max(LEAST, SHARE * len(seen))
                and (lift := many / len(seen) / (every[label] / len(photos))) >= LIFT
            }
            best = sorted(worth, key=lambda label: -worth[label])[: MOST - 1]
            labels[trip.key] = [trip.kind, *(names[label] for label in best)]
        called = read_setting(con, NAMES, {})
        labels = {
            key: list(dict.fromkeys(str(called.get(label, label)) for label in some))
            for key, some in labels.items()
        }
        for key, chosen in read_setting(con, KEPT, {}).items():
            if trip := find_again(key, trips):
                labels[trip.key] = [str(label) for label in chosen]
        return labels


def set_labels(
    con: sqlite3.Connection, trip: Trip, labels: list[str] | None, trips: Iterable[Trip]
) -> None:
    """Give a trip the labels that the user wants or, without them, those that it had."""
    trips = list(trips)
    kept = {k: v for k, v in read_setting(con, KEPT, {}).items() if find_again(k, trips) != trip}
    if labels is not None:
        kept[trip.key] = labels
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (KEPT, json.dumps(kept)))


def rename_label(con: sqlite3.Connection, old: str, new: str) -> None:
    """Call a label in another way in all the trips. With the name of another one, they are one."""
    called = {
        ours: new if name == old else name for ours, name in read_setting(con, NAMES, {}).items()
    }
    if old in LABELS or old in KINDS:
        called.setdefault(old, new)
    called = {ours: name for ours, name in called.items() if ours != name}
    kept = {
        key: list(dict.fromkeys(new if label == old else label for label in some))
        for key, some in read_setting(con, KEPT, {}).items()
    }
    with con:
        con.executemany(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)",
            [(NAMES, json.dumps(called)), (KEPT, json.dumps(kept))],
        )


def count_labels(labels: dict[str, list[str]]) -> list[str]:
    """Return all those in use, first the most common."""
    times = Counter(label for some in labels.values() for label in some)
    return sorted(times, key=lambda label: (-times[label], label))
