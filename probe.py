import ssl, socket, threading, sys, traceback
from facefinder import safe
print(ssl.OPENSSL_VERSION, ssl.HAS_PSK)
def go(tag, psk="k"):
    server = safe.answer_with(lambda c: psk); inner = safe._inside(server)
    l = socket.create_server(("127.0.0.1", 0)); port = l.getsockname()[1]
    def srv():
        try:
            c, _ = l.accept(); inner.wrap_socket(c, server_side=True).send(b"x")
        except Exception: traceback.print_exc()
    t = threading.Thread(target=srv); t.start()
    c = safe._inside(safe._context(ssl.PROTOCOL_TLS_CLIENT)); c.set_psk_client_callback(lambda _: ("aa", safe._key("k")))
    try: print(tag, c.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5)).recv(1))
    except Exception: traceback.print_exc()
    t.join(5)
go("plain")
import truststore; truststore.inject_into_ssl(); go("truststore")
