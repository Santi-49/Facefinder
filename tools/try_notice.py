"""Show a notice on Windows, press it as Windows does, and see that the program gets it."""

import http.server
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()  # also for the one that Windows opens

from PIL import Image  # noqa: E402

from facefinder import awake, config, toast  # noqa: E402

OUT = Path(sys.argv[1]).absolute()
OUT.mkdir(exist_ok=True)
calls = []


class Program(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        calls.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"true")


server = http.server.HTTPServer(("127.0.0.1", 0), Program)
threading.Thread(target=server.serve_forever, daemon=True).start()
config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
(config.CACHE_DIR / config.DOOR).write_text(str(server.server_port))
icon = config.CACHE_DIR / "icon.png"
Image.open(Path(config.__file__).parent / "static" / "facefinder.ico").convert("RGBA").save(icon)
toast.register(icon)


def shell(order: str) -> str:
    done = subprocess.run(["powershell", "-NoProfile", "-Command", order], capture_output=True,
                          text=True)  # fmt: skip
    return (done.stdout + done.stderr).strip()


ticket = "ab" * 8
buttons = [("Una hora más", True), ("Está bien así", False)]
began = time.time()
shown = toast.show(
    toast.write("La visita acaba en 15 minutos", "Prueba con ñ y «comillas».", buttons, ticket),
    "ending", 20,
)  # fmt: skip
print("shown", shown, round(time.time() - began, 1), "s")
time.sleep(2)
print("in the list:", shell(
    "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,"
    "ContentType=WindowsRuntime]>$null;"
    "[Windows.UI.Notifications.ToastNotificationManager]::History.GetHistory('Facefinder')"
    " | % { $_.Tag; $_.Content.GetXml() }"
))  # fmt: skip
print(shell(
    "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
    "$s=[Windows.Forms.Screen]::PrimaryScreen.Bounds;"
    "$b=New-Object Drawing.Bitmap $s.Width,$s.Height;"
    "[Drawing.Graphics]::FromImage($b).CopyFromScreen(0,0,0,0,$b.Size);"
    f"$b.Save('{OUT / 'notice.png'}')"
))  # fmt: skip
print(shell(f"Start-Process 'facefinder:{ticket}/0'"))
for _ in range(40):
    if calls:
        break
    time.sleep(0.5)
print("the program was asked for", calls)
keeper = awake.Awake()
keeper.set(True)
requests = shell("powercfg /requests")
print(requests)
keeper.set(False)
assert shown
assert calls == [f"/facefinder/aviso/{ticket}/0"]
assert "python" in requests.lower(), "it is not kept awake"
