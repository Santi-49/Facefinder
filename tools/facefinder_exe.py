"""Where Facefinder.exe starts."""

import io
import multiprocessing
import sys
import traceback
from pathlib import Path

from facefinder import config, splash, toast


def check() -> None:
    """Use everything that comes in libraries of its own, to know that none was left out."""
    import av
    import cv2
    import numpy as np
    import onnxruntime
    import pillow_heif
    import tokenizers
    from PIL import Image

    picture = np.full((64, 64, 3), 90, np.uint8)
    assert cv2.imdecode(cv2.imencode(".jpg", picture)[1], cv2.IMREAD_COLOR).shape == picture.shape
    assert np.allclose(np.linalg.inv(np.eye(3)), np.eye(3))
    pillow_heif.register_heif_opener()
    heic = io.BytesIO()
    Image.fromarray(picture).save(heic, "HEIF")
    assert Image.open(heic).convert("RGB").size == (64, 64)
    for codec in ("libx264", "libx265"):
        with av.open(film := io.BytesIO(), "w", "mp4") as target:
            stream = target.add_stream(codec, 10)
            stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
            for _ in range(5):
                target.mux(stream.encode(av.VideoFrame.from_ndarray(picture)))
            target.mux(stream.encode())
        film.seek(0)
        with av.open(film) as source:
            assert len(list(source.decode(video=0))) == 5
    assert tokenizers.__version__ and onnxruntime.get_available_providers()
    if sys.platform == "win32":
        import pystray
        import webview

        assert "DmlExecutionProvider" in onnxruntime.get_available_providers()
        assert pystray.Icon and webview.create_window


if __name__ == "__main__":
    # The window is another process of the same .exe, and it does not need all the libraries that
    # the program does: they are loaded after this, or it would take twice as long to open
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["check"]:  # only when it is built
        try:
            check()
        except Exception:
            Path(sys.argv[2]).write_text(traceback.format_exc(), encoding="utf-8")
            sys.exit(1)
        sys.exit()
    order = sys.argv[1:] or ["app"]
    if toast.is_ours(order[0]):  # nothing else of what comes with it counts, as anybody can send it
        if toast.pass_on(order[0]):
            sys.exit()
        order = ["app"]
    if order == ["app"]:
        splash.show(config.CACHE_DIR)
    from facefinder.cli import main

    try:
        main(order)
    finally:
        splash.close()
