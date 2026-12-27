"""How two paired computers talk: nobody else in the network can listen, nor pretend to be one.

Both already have the same key, since somebody let one of them in. It is what closes what they
say (TLS with a shared key), so there are no certificates to make or to accept.
"""

import secrets
import ssl
import urllib.request
from collections.abc import Callable
from functools import lru_cache
from hashlib import sha256
from ipaddress import ip_address

CIPHERS = "ECDHE-PSK-CHACHA20-POLY1305"
# The usual numbers to agree on a key in sight of others (RFC 3526, 2048 bits)
PRIME = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A0879"
    "8E3404DDEF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B"
    "0BFF5CB6F406B7EDEE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA4836"
    "1C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804"
    "F1746C08CA18217C32905E462E36CE3BE39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6"
    "955817183995497CEA956AE515D2261898FA051015728E5A8AACAA68FFFFFFFFFFFFFFFF",
    16,
)


def _context(kind: int) -> ssl.SSLContext:
    context = ssl.SSLContext(kind)
    if kind == ssl.PROTOCOL_TLS_CLIENT:  # what proves who it is, is the key
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.set_ciphers(CIPHERS)
    # That of truststore also looks for a certificate, and here there is none: the key is enough
    real = _inside(context)
    real.sslsocket_class, real.sslobject_class = ssl.SSLSocket, ssl.SSLObject
    return context


def _inside(context: ssl.SSLContext) -> ssl.SSLContext:
    """Return the real one: that of truststore, which goes around it, knows no such keys."""
    return getattr(context, "_ctx", context)


def _key(key: str) -> bytes:
    return sha256(b"facefinder " + key.encode()).digest()


def answer_with(find: Callable[[str], str | None]) -> ssl.SSLContext:
    """Return how to answer the paired computers. The key of each one is looked for by its id."""
    context = _context(ssl.PROTOCOL_TLS_SERVER)

    def look(computer: str | None) -> bytes:
        key = find(computer or "")
        return _key(key) if key else b""  # nobody without a key is answered

    _inside(context).set_psk_server_callback(look)
    return context


@lru_cache(20)
def opener(me: str, key: str) -> urllib.request.OpenerDirector:
    """Return what asks another computer, which only answers if it has the same key."""
    context = _inside(_context(ssl.PROTOCOL_TLS_CLIENT))
    context.set_psk_client_callback(lambda _: (me, _key(key)))
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )


def make_half() -> tuple[int, str]:
    """Return half of a new key, which is kept, and what is told to the other computer."""
    half = secrets.randbits(512)
    return half, f"{pow(2, half, PRIME):x}"


def join_halves(half: int, told: str) -> bytes:
    """Return the key that both of them can make, and nobody who was listening."""
    other = int(told[:600], 16)
    if not 1 < other < PRIME - 1:
        raise ValueError(told)
    return sha256(pow(other, half, PRIME).to_bytes(256, "big")).digest()


def hide(data: bytes, key: bytes) -> bytes:
    """Hide a short text with a key that is used only once. It is also how to read it."""
    return bytes(a ^ b for a, b in zip(data, key, strict=True))


def is_in_house(ip: str) -> bool:
    """Tell whether an address can be of something in the house."""
    try:
        where = ip_address(ip)
    except ValueError:
        return False
    return where.is_private and not (where.is_loopback or where.is_unspecified)
