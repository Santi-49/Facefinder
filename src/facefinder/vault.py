"""The key of the house, which closes what is written in the disks.

Every computer of the house has it, and they give it to each other when they talk. Whoever finds a
disk sees the photos in it, but not who is in them. When a computer leaves the house there is a new
key, and the old ones are kept to read what is not written again yet.
"""

import json
import secrets
import sqlite3
import time
from base64 import b32decode, b32encode
from hashlib import sha256
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import db

KEYS = "house_keys"  # in the settings, by its id: {"key", "at"}
CLOSED = "copies_closed"  # the id of the key that closes the names of our backups, if any
MAGIC = b"FFC1"
ID, NONCE, TAG = 8, 12, 16  # bytes
PART = 1 << 22  # bytes of a long file that are closed each time


class VaultError(Exception):
    """It was closed with a key that this computer does not have, or it is damaged."""


def _name(key: bytes) -> str:
    return sha256(b"facefinder id " + key).hexdigest()[:ID]


def _cipher(key: bytes) -> AESGCM:
    return AESGCM(sha256(b"facefinder disk " + key).digest())


def read(con: sqlite3.Connection) -> dict[str, dict]:
    """Return all the keys that this computer knows."""
    return db.read_setting(con, KEYS, {})


def closes_copies(con: sqlite3.Connection) -> str:
    """Return the id of the key that closes the names of the backups, or nothing.

    It is always the one of the code that the user keeps, although the house has a new one since.
    """
    name = db.read_setting(con, CLOSED, "")
    return name if name in read(con) else ""


def close_copies(con: sqlite3.Connection, on: bool) -> None:
    """Close from now on the names of the backups of this computer, or not."""
    name = (closes_copies(con) or current(con)[0]) if on else ""
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (CLOSED, json.dumps(name)))


def _write(con: sqlite3.Connection, keys: dict[str, dict]) -> None:
    with con:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (KEYS, json.dumps(keys)))


def current(con: sqlite3.Connection) -> tuple[str, bytes]:
    """Return the id and the key that is used now, which is the last one. There is always one."""
    keys = read(con)
    if not keys:
        renew(con)
        keys = read(con)
    name = max(keys, key=lambda one: (keys[one]["at"], one))
    return name, bytes.fromhex(keys[name]["key"])


def renew(con: sqlite3.Connection) -> None:
    """Use a new key from now on, as somebody has left the house."""
    key = secrets.token_bytes(16)
    _write(con, read(con) | {_name(key): {"key": key.hex(), "at": time.time()}})


def add(con: sqlite3.Connection, told: dict[str, dict]) -> bool:
    """Keep the keys that another computer has. Return whether any is new."""
    keys, now = read(con), time.time()
    new = {}
    for one in told.values():
        key = bytes.fromhex(str(one["key"]))
        if len(key) == 16 and _name(key) not in keys:
            new[_name(key)] = {"key": key.hex(), "at": min(float(one["at"]), now)}
    if new:
        _write(con, keys | new)
    return bool(new)


def seal(con: sqlite3.Connection, data: bytes) -> bytes:
    """Close something with the key of the house."""
    name, key = current(con)
    nonce = secrets.token_bytes(NONCE)
    head = MAGIC + name.encode()
    return head + nonce + _cipher(key).encrypt(nonce, data, head)


def unseal(con: sqlite3.Connection, data: bytes) -> bytes:
    """Open what somebody of the house closed."""
    head, rest = data[: len(MAGIC) + ID], data[len(MAGIC) + ID :]
    key = read(con).get(head[len(MAGIC) :].decode("ascii", "replace"))
    if not head.startswith(MAGIC) or not key:
        raise VaultError("There is no key for it")
    try:
        cipher = _cipher(bytes.fromhex(key["key"]))
        return cipher.decrypt(rest[:NONCE], rest[NONCE:], head)
    except (InvalidTag, ValueError) as error:
        raise VaultError("It is damaged") from error


def seal_file(con: sqlite3.Connection, source: Path, target: Path) -> None:
    """Close a long file, in parts. Each one knows its place, so that none can be missing."""
    name = closes_copies(con) or current(con)[0]
    key = bytes.fromhex(read(con)[name]["key"])
    cipher, head = _cipher(key), MAGIC + name.encode()
    with source.open("rb") as old, target.open("wb") as new:
        new.write(head)
        number, part = 0, old.read(PART)
        while True:
            following = old.read(PART)
            nonce = secrets.token_bytes(NONCE)
            where = head + number.to_bytes(8, "big") + bytes([not following])
            new.write(nonce + cipher.encrypt(nonce, part, where))
            if not following:
                return
            number, part = number + 1, following


def unseal_file(con: sqlite3.Connection, source: Path, target: Path) -> None:
    """Open what seal_file closed."""
    with source.open("rb") as old, target.open("wb") as new:
        head = old.read(len(MAGIC) + ID)
        key = read(con).get(head[len(MAGIC) :].decode("ascii", "replace"))
        if not head.startswith(MAGIC) or not key:
            raise VaultError("There is no key for it")
        cipher, whole = _cipher(bytes.fromhex(key["key"])), NONCE + PART + TAG
        number, part = 0, old.read(whole)
        while True:
            following = old.read(whole)
            where = head + number.to_bytes(8, "big") + bytes([not following])
            try:
                new.write(cipher.decrypt(part[:NONCE], part[NONCE:], where))
            except (InvalidTag, ValueError) as error:
                raise VaultError("It is damaged") from error
            if not following:
                return
            number, part = number + 1, following


def can_open(con: sqlite3.Connection, path: Path) -> bool:
    """Tell whether there is a key here for a closed file."""
    with path.open("rb") as file:
        return file.read(len(MAGIC) + ID)[len(MAGIC) :].decode("ascii", "replace") in read(con)


def is_sealed(path: Path) -> bool:
    """Tell whether a file is closed."""
    try:
        with path.open("rb") as file:
            return file.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


# The key that is used now, for the user to keep it out of the computers


def write_code(con: sqlite3.Connection) -> str:
    """Return the key of the copies as something that can be written by hand."""
    key = bytes.fromhex(read(con)[closes_copies(con) or current(con)[0]]["key"])
    text = b32encode(key + sha256(key).digest()[:2]).decode().rstrip("=")
    return "-".join(text[i : i + 5] for i in range(0, len(text), 5))


def read_code(con: sqlite3.Connection, text: str) -> bool:
    """Keep the key of a code. Return whether it is well written."""
    clean = "".join(text.upper().replace("0", "O").replace("1", "I").replace("8", "B").split())
    clean = clean.replace("-", "")
    try:
        data = b32decode(clean + "=" * (-len(clean) % 8))
    except ValueError:
        return False
    key, check = data[:16], data[16:]
    if len(data) != 18 or sha256(key).digest()[:2] != check:
        return False
    keys = read(con)
    at = keys.get(_name(key), {}).get("at", 1)  # older than any other: the house may have a new one
    _write(con, keys | {_name(key): {"key": key.hex(), "at": at}})
    return True
