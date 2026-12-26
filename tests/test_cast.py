"""What the television tells Google Cast, against a television that is only pretended."""

import json
import struct

import pytest

from facefinder import cast


class Line:
    """The connection with a television that shows photos in an app."""

    def __init__(self, status):
        self.status, self.sent, self.left = status, [], b""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def sendall(self, data):
        self.sent.append(data)
        if b"tp.media" in data or b"cast.media" in data:
            assert b"place-7" in data
            self._say({"type": "MEDIA_STATUS", "status": self.status})
        elif b"cast.receiver" in data:
            apps = [{"appId": "1A2B3C4D", "transportId": "place-7"}]
            self._say({"type": "RECEIVER_STATUS", "status": {"applications": apps}})

    def _say(self, content):
        body = b"\x08\x00" + json.dumps(content).encode()
        self.left += struct.pack(">I", len(body)) + body

    def recv(self, size):
        some, self.left = self.left[:size], self.left[size:]
        return some


GOOD = {"playerState": "PLAYING", "media": {"duration": 60}, "supportedMediaCommands": 195}


@pytest.mark.parametrize(
    ("status", "said"),
    [
        ([GOOD], "ajustes"),
        ([], "no dice qué foto"),
        ([GOOD | {"media": {}}], "no dice qué foto"),
        ([GOOD | {"media": {"contentId": "x"}}], "1.8"),
        ([GOOD | {"supportedMediaCommands": 0}], "no pueden cambiar"),
    ],
)
def test_says_why_the_phones_show_nothing(monkeypatch, status, said):
    line = Line(status)
    monkeypatch.setattr(cast.socket, "create_connection", lambda *_: line)
    monkeypatch.setattr(cast.ssl.SSLContext, "wrap_socket", lambda *_: line)
    assert said in cast.explain_notice("192.168.1.20", "1A2B3C4D")
    assert cast.explain_notice("192.168.1.20", "00000000") == "La tele no ha abierto la aplicación."
