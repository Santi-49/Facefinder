"""Give the bar of the window the colours of the page, so that both look like one piece.

It keeps the frame of Windows, with which everybody knows how to move, resize and snap it.
"""

import ctypes
import logging
import multiprocessing
import sys

log = logging.getLogger(__name__)

# Background and text, as --bg and --ink in style.css
LIGHT, DARK = ("#ffffff", "#18211d"), ("#1b211e", "#edf2ef")
DARK_MODE, CAPTION, TEXT = 20, 35, 36  # what DwmSetWindowAttribute calls them


def is_dark() -> bool:
    """Tell whether the programs are dark in the settings of Windows."""
    if sys.platform != "win32":
        return False
    import winreg

    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return not winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
    except OSError:
        return False


def to_number(colour: str) -> int:
    """Return a colour as Windows wants it, with the red at the end."""
    red, green, blue = bytes.fromhex(colour[1:])
    return blue << 16 | green << 8 | red


def paint(window: int, dark: bool) -> bool:
    """Colour the bar of a window. Return False before Windows 11, which cannot do it."""
    background, text = DARK if dark else LIGHT
    done = 0
    for name, value in (
        (DARK_MODE, int(dark)),
        (CAPTION, to_number(background)),
        (TEXT, to_number(text)),
    ):
        number = ctypes.c_int(value)
        handle = ctypes.c_void_p(window)
        done = ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, name, ctypes.byref(number), 4)
    return done == 0


def find_ours() -> list[int]:
    """Return the windows of the program, which are in a process of their own."""
    ours = {child.pid for child in multiprocessing.active_children()}
    found = []
    kind = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    @kind
    def look(window: int, _: int) -> bool:
        process = ctypes.c_ulong()
        handle = ctypes.c_void_p(window)
        ctypes.windll.user32.GetWindowThreadProcessId(handle, ctypes.byref(process))
        if process.value in ours and ctypes.windll.user32.IsWindowVisible(handle):
            found.append(window)
        return True

    ctypes.windll.user32.EnumWindows(look, None)
    return found


class Bar:
    """Keeps the bar of the window as the page, also when Windows goes from light to dark."""

    def __init__(self) -> None:
        self._painted: tuple[list[int], bool] | None = None

    def refresh(self) -> None:
        """Paint it if something changed. A window that stays plain is not worth a failure."""
        try:
            now = find_ours(), is_dark()
            if now != self._painted:
                self._painted = now
                for window in now[0]:
                    paint(window, now[1])
        except Exception:
            log.warning("The bar of the window could not be coloured", exc_info=True)
