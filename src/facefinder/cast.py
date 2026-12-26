"""Ask a television about Google Cast, and open there the app that somebody registered."""

import json
import re
import socket
import ssl
import struct
from collections.abc import Iterator

PORT = 8009
WAIT = 8  # seconds
SPACE = "urn:x-cast:com.google.cast."
ID = re.compile(r"[0-9A-F]{8}")


class CastError(Exception):
    """What went wrong, told to the user."""


def clean_id(text: str) -> str:
    """Return the identifier of an app as Google writes it, or complain."""
    found = text.strip().upper()
    if not ID.fullmatch(found):
        raise CastError("El código tiene 8 letras y números, como 1A2B3C4D.")
    return found


def is_ready(ip: str, app: str) -> bool:
    """Return whether the television lets that app be opened."""
    question = {"type": "GET_APP_AVAILABILITY", "appId": [app]}
    for answer in _talk(ip, question):
        if answer.get("responseType") == "GET_APP_AVAILABILITY":
            return answer.get("availability", {}).get(app) == "APP_AVAILABLE"
    raise CastError("La tele no contesta. Vuelve a intentarlo.")


def open_app(ip: str, app: str) -> None:
    """Open the app, unless somebody is using Cast for something else, as music."""
    for answer in _talk(ip, {"type": "GET_STATUS"}):
        if answer.get("type") == "RECEIVER_STATUS":
            busy = [
                one.get("displayName") or "otra aplicación"
                for one in answer["status"].get("applications", [])
                if not one.get("isIdleScreen") and one.get("appId") != app
            ]
            if busy:
                raise CastError(f"La tele está con {busy[0]}. Ciérralo allí y vuelve a probar.")
            break
    # Only the app of the television: the other kind is a page of Google with nothing to show
    for answer in _talk(ip, {"type": "LAUNCH", "appId": app, "supportedAppTypes": ["ANDROID_TV"]}):
        if answer.get("type") == "LAUNCH_ERROR":
            raise CastError(f"La tele no ha podido abrirla ({answer.get('reason', 'sin motivo')}).")
        if answer.get("type") != "RECEIVER_STATUS":
            continue  # before, it tells how the launch is going
        apps = answer["status"].get("applications", [])
        if any(one.get("appId") == app for one in apps):
            return
    raise CastError("La tele no contesta. Vuelve a intentarlo.")


def explain_notice(ip: str, app: str) -> str:
    """Say what is missing for the phones to show the notice, reading the same as they do."""
    for answer in _talk(ip, {"type": "GET_STATUS"}, app):
        if answer.get("type") != "MEDIA_STATUS":
            continue
        seen = next(iter(answer.get("status", [])), None)
        if not seen or seen.get("playerState") == "IDLE" or not seen.get("media"):
            return "La tele está abierta, pero no dice qué foto enseña."
        if not seen["media"].get("duration"):
            return "Falta la aplicación 1.8 en la tele: esta no dice todo lo que pide Google."
        if not seen.get("supportedMediaCommands"):
            return (
                "Los móviles no pueden cambiar la tele, y así Google no enseña el aviso. Déjalos"
                " en «Móviles y otras pantallas»."
            )
        return (
            "La tele lo cuenta todo bien. Si no sale en el móvil, mira en sus ajustes: Google,"
            " Dispositivos y uso compartido, Opciones de envío."
        )
    return "La tele no ha abierto la aplicación."


def _talk(ip: str, question: dict, app: str = "") -> Iterator[dict]:
    """Send something and return what the television says from then on, for a while.

    With an app, the question is for it, once the television tells where it is.
    """
    context = ssl.create_default_context()
    context.check_hostname = False  # each television makes its own certificate
    context.verify_mode = ssl.CERT_NONE
    try:
        with (
            socket.create_connection((ip, PORT), WAIT) as plain,
            context.wrap_socket(plain) as line,
        ):
            line.sendall(pack("tp.connection", {"type": "CONNECT"}))
            first = {"type": "GET_STATUS"} if app else question
            line.sendall(pack("receiver", first | {"requestId": 1}))
            while True:
                size = struct.unpack(">I", _read(line, 4))[0]
                message = _read(line, size)
                start = message.find(b'{"')  # the text goes at the end, and the rest is known
                if start < 0:
                    continue
                answer = json.loads(message[start:].decode())
                if app and answer.get("type") == "RECEIVER_STATUS":
                    apps = answer["status"].get("applications", [])
                    place = next((a["transportId"] for a in apps if a.get("appId") == app), "")
                    if not place:
                        return
                    app = ""
                    line.sendall(pack("tp.connection", {"type": "CONNECT"}, place))
                    line.sendall(pack("media", question | {"requestId": 2}, place))
                yield answer
    except (OSError, ValueError) as error:
        raise CastError("La tele no contesta. Comprueba que está encendida.") from error


def _read(line: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        some = line.recv(size - len(data))
        if not some:
            raise OSError("closed")
        data += some
    return data


def pack(space: str, content: dict, target: str = "receiver-0") -> bytes:
    """Write a message of Cast: a few fields in the format of Protocol Buffers."""

    def text(field: int, value: str) -> bytes:
        data = value.encode()
        size, amount = len(data), b""
        while size > 127:
            amount += bytes([size & 127 | 128])
            size >>= 7
        return bytes([field << 3 | 2]) + amount + bytes([size]) + data

    body = (
        b"\x08\x00"  # the version
        + text(2, "sender-0")
        + text(3, target)
        + text(4, SPACE + space)
        + b"\x28\x00"  # it is text
        + text(6, json.dumps(content))
    )
    return struct.pack(">I", len(body)) + body
