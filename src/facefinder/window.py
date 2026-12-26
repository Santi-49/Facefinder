"""Put the bar of the window inside the page, so that both are one piece.

It keeps the frame of Windows, with which everybody knows how to move, resize and snap it: only its
bar is taken away, and the page does the same (see .top.own in style.css). Where that cannot be
done, the bar of Windows stays, with the colours of the page.
"""

import ctypes
import logging
import multiprocessing
import sys
import time
import urllib.request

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


NC_CALC_SIZE = 0x0083  # Windows asks how much of the window is for the page
FRAME, PADDING = 33, 92  # what GetSystemMetricsForDpi calls the edge of a window
AS_IT_WAS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # the same place, but a new frame
_kept = []  # Windows calls it for as long as the window lives


class _Rect(ctypes.Structure):
    _fields_ = [(name, ctypes.c_long) for name in ("left", "top", "right", "bottom")]


def take_bar(address: str) -> None:
    """Leave the window without its bar, and tell the program. It runs in the process of the window.

    See start_args in app.py. If something fails, the bar of Windows stays.
    """
    try:
        import webview
        from System import Action

        done = []

        def change() -> None:
            inside = form.webview.CoreWebView2
            if inside and not done:
                # From now on, what the page marks moves the window, as the bar did
                inside.Settings.IsNonClientRegionSupportEnabled = True
                done.append(_without_bar(form.Handle.ToInt64()))

        for _ in range(300):  # the window, and the browser inside, take a moment to be there
            form = webview.windows[0].native
            if form and form.IsHandleCreated:
                form.Invoke(Action(change))
            if done:
                break
            time.sleep(0.05)
        if done and done[0]:
            request = urllib.request.Request(f"{address}/window/ready", b"")
            browser = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            browser.open(request, timeout=10).close()
            # Both things count from the next page. Not Reload: the first one may not be there yet
            form.Invoke(Action(lambda: form.webview.CoreWebView2.Navigate(address)))
    except Exception:
        log.warning("The window keeps the bar of Windows", exc_info=True)


def _without_bar(window: int) -> bool:
    """Give the page the place of the bar. It has to be called by the thread of the window."""
    user, common = ctypes.windll.user32, ctypes.windll.comctl32
    handle, number, size = ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t
    kind = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, handle, number, size, ctypes.c_ssize_t, size, size)
    common.DefSubclassProc.argtypes = [handle, number, size, ctypes.c_ssize_t]
    common.DefSubclassProc.restype = ctypes.c_ssize_t
    common.SetWindowSubclass.argtypes = [handle, kind, size, size]

    @kind
    def answer(here, message, wide, long, _, __) -> int:
        if message != NC_CALC_SIZE or not wide:
            return common.DefSubclassProc(here, message, wide, long)
        place = ctypes.cast(ctypes.c_void_p(long), ctypes.POINTER(_Rect)).contents
        top = place.top
        common.DefSubclassProc(here, message, wide, long)  # the other three edges
        place.top = top
        if user.IsZoomed(handle(here)):  # then a part of the window is out of the screen
            dots = user.GetDpiForWindow(handle(here))
            place.top += sum(user.GetSystemMetricsForDpi(i, dots) for i in (FRAME, PADDING))
        return 0

    _kept.append(answer)
    if not common.SetWindowSubclass(window, answer, 1, 0):
        return False
    user.SetWindowPos(handle(window), None, 0, 0, 0, 0, AS_IT_WAS)
    return True
