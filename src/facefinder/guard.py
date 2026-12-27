"""What keeps out whoever should not ask: other web pages, and those who send too much."""

import secrets
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

HERE = ("127.0.0.1", "localhost")
MOST = 1 << 20  # bytes that anybody may send
MOST_KNOWN = 1 << 28  # and those that are let in


class OnlyHere:
    """Lets only the pages of the program use the program.

    A web page that is open in the browser of this computer can ask for things here too. The
    browser says in which address it is, and whom it thinks that it is asking.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer only what comes from here."""
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host, origin = headers.get("host", ""), headers.get("origin")
        ours = _name(f"//{host}") in HERE
        if not ours or origin is not None and urlsplit(origin).netloc != host:
            await _refuse(scope, receive, send, 403)
            return

        async def answer(message: Message) -> None:
            if message["type"] == "http.response.start":
                told = MutableHeaders(scope=message)
                told.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
                told.setdefault("X-Content-Type-Options", "nosniff")
            await send(message)

        await self._app(scope, receive, answer)


class NewKey:
    """Changes the key of an address without the televisions noticing it.

    They keep the one that they were given when they were set up, which still opens for them.
    """

    def __init__(
        self, app: ASGIApp, old: str, new: Callable[[], str], is_television: Callable[[str], bool]
    ) -> None:
        self._app, self._old, self._new, self._is_television = app, old, new, is_television

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer to the new key and, if there is one, only to the televisions with the old one."""
        new = self._new()
        if scope["type"] == "http" and new:
            key, slash, rest = scope["path"].removeprefix("/").partition("/")
            if secrets.compare_digest(key.encode(), new.encode()):
                path = f"/{self._old}{slash}{rest}"
                scope = scope | {"path": path, "raw_path": path.encode()}
            elif secrets.compare_digest(key.encode(), self._old.encode()):
                if not self._is_television(scope["client"][0] if scope["client"] else ""):
                    await _refuse(scope, receive, send, 404)
                    return
        await self._app(scope, receive, send)


class NotTooMuch:
    """Refuses what is so long that it would fill the memory, before it is read."""

    def __init__(self, app: ASGIApp, knows: Callable[[str], bool] = lambda _: False) -> None:
        self._app, self._knows = app, knows

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer only what has a reasonable length."""
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD"):
            await self._app(scope, receive, send)
            return
        said = Headers(scope=scope).get("content-length", "")
        # Who does not say how long it is may not send anything: ours always do
        length = int(said) if said.isascii() and said.isdigit() else None
        chunked = "transfer-encoding" in Headers(scope=scope)
        long = chunked or (length or 0) > MOST
        if long and (length is None or length > MOST_KNOWN or not self._knows(scope["path"])):
            await _refuse(scope, receive, send, 413)
            return
        await self._app(scope, receive, send)


def _name(address: str) -> str:
    try:
        return urlsplit(address).hostname or ""
    except ValueError:
        return ""


async def _refuse(scope: Scope, receive: Receive, send: Send, status: int) -> None:
    if scope["type"] == "websocket":
        await receive()
        await send({"type": "websocket.close", "code": 1008})
        return
    await PlainTextResponse("", status)(scope, receive, send)
