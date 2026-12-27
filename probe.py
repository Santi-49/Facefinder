import asyncio, logging, ssl, socket, sys, threading, traceback
from facefinder import safe
logging.basicConfig(level=logging.DEBUG, stream=sys.stdout)
def client(port):
    c = safe._inside(safe._context(ssl.PROTOCOL_TLS_CLIENT)); c.set_psk_client_callback(lambda _: ("aa", safe._key("k")))
    return c.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5)).recv(1)
def sync(tag):
    inner = safe._inside(safe.answer_with(lambda c: "k"))
    l = socket.create_server(("127.0.0.1", 0)); port = l.getsockname()[1]
    def srv():
        try:
            c, _ = l.accept(); inner.wrap_socket(c, server_side=True).send(b"x")
        except Exception: traceback.print_exc(file=sys.stdout)
    t = threading.Thread(target=srv); t.start()
    try: print(tag, client(port), flush=True)
    except Exception: traceback.print_exc(file=sys.stdout)
    t.join(5)
def aio(tag, kind, wrap=lambda c: c):
    async def main():
        def find(c):
            print("asked", repr(c), flush=True); return "k"
        async def on(r, w):
            w.write(b"x"); await w.drain(); w.close()
        s = await asyncio.start_server(on, "127.0.0.1", 0, ssl=wrap(safe.answer_with(find)))
        asyncio.get_running_loop().set_debug(True)
        port = s.sockets[0].getsockname()[1]
        try: print(tag, await asyncio.to_thread(client, port), flush=True)
        except Exception as e: print(tag, "BAD", e, flush=True)
    asyncio.run(main(), loop_factory=kind)
print(ssl.OPENSSL_VERSION, flush=True)
sync("plain"); aio("aio proactor", asyncio.new_event_loop)
if sys.platform == "win32": aio("aio selector", asyncio.SelectorEventLoop)
import truststore; truststore.inject_into_ssl()
sync("trust")
aio("trust proactor", asyncio.new_event_loop)
if sys.platform == "win32": aio("trust selector", asyncio.SelectorEventLoop)
