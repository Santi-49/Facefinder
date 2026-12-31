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
from collections.abc import Callable
from pathlib import Path
from threading import Thread

from . import polite

log = logging.getLogger(__name__)

# Background and text, as --shell and --ink in style.css
LIGHT, DARK = ("#edf0f6", "#161b26"), ("#0f1218", "#eceff6")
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


def bring_front() -> None:
    """Leave the window in front of the others, as it was before being minimised.

    From here and not from its own process: there, changing it from another thread waits for the
    function that takes the bar away, which waits for that thread.
    """
    user = ctypes.windll.user32
    for window in find_ours():
        handle = ctypes.c_void_p(window)
        if user.IsIconic(handle):
            user.ShowWindowAsync(handle, 9)  # SW_RESTORE
        for place in (-1, -2):  # over all of them, and then as one more
            user.SetWindowPos(handle, ctypes.c_void_p(place), 0, 0, 0, 0, 0x4000 | 0x0001 | 0x0002)
        user.SetForegroundWindow(handle)


def is_in_front() -> bool:
    """Tell whether the user has our window before them."""
    if sys.platform != "win32" or not multiprocessing.active_children():
        return False
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = ctypes.c_void_p
    return user.GetForegroundWindow() in find_ours()


class Bar:
    """Keeps the bar of the window as the page, also when Windows goes from light to dark."""

    def __init__(self) -> None:
        self._painted: tuple[list[int], bool] | None = None

    def refresh(self) -> None:
        """Paint it if something changed. A window that stays plain is not worth a failure."""
        try:
            if not multiprocessing.active_children():
                return  # there is no window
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


def take_bar(address: str, page: str = "") -> None:
    """Leave the window without its bar, and tell the program. It runs in the process of the window.

    See start_args in app.py. If something fails, the bar of Windows stays.
    """
    try:
        import webview
        from System import Action

        done, last = [], [None]  # the page that was asked for last

        def begins(_, told) -> None:
            last[0] = told.NavigationId

        def come_back(_, told) -> None:
            """Try again a page that did not come, as when the computer went to sleep meanwhile.

            Else there is only the page of errors of Windows, without even a button to close.
            """
            # A page that is left for another one ends like that too. There is nothing to ask for
            # again, and doing it would leave the other one: the window stayed white for ever
            page = told.NavigationId
            if told.IsSuccess or page != last[0]:
                return

            def again() -> None:
                time.sleep(2)
                if page == last[0]:
                    form.Invoke(Action(lambda: form.webview.CoreWebView2.Reload()))

            Thread(target=again, daemon=True).start()

        def change() -> None:
            inside = form.webview.CoreWebView2
            if inside and not done:
                # From now on, what the page marks moves the window, as the bar did
                inside.Settings.IsNonClientRegionSupportEnabled = True
                inside.NavigationStarting += begins
                inside.NavigationCompleted += come_back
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
            form.Invoke(Action(lambda: form.webview.CoreWebView2.Navigate(address + page)))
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


WINDOW_ARGS, START_ARGS = 12, 14  # their place among the arguments of the process of the window


class Keeper:
    """Opens the window, and lets the program go on without it.

    The window is a process with a whole browser. When it is closed all of that is given back, and
    only the server stays, for the television and the other computers.
    """

    def __init__(self, stays: Callable[[], bool], hidden: bool = False) -> None:
        self._stays = stays  # whether it goes on when the window is closed
        self._hidden = hidden  # whether it begins without it
        self._process: multiprocessing.Process | None = None
        self._arguments: tuple = ()
        self._leaving = False
        self.closed: Callable[[], None] = lambda: None  # what to do when it stays alone
        self.is_large: Callable[[], bool] = lambda: True  # whether it opens in all the screen

    @property
    def is_open(self) -> bool:
        """Whether there is a window."""
        return self._process is not None and self._process.is_alive()

    def activate(
        self, protocol, host, port, title, width, height, fullscreen, frameless, _, favicon
    ) -> None:
        """Take the place of what NiceGUI does, which ends the program with its window."""
        from nicegui import core
        from nicegui.native import native
        from nicegui.native.event_manager import event_manager

        native.create_queues()
        event_manager.start()
        ours = core.app.native
        self._arguments = (
            protocol, host, port, title, width, height, fullscreen, frameless,
            native.method_queue, native.response_queue, native.event_sender, favicon,
            dict(ours.window_args), dict(ours.settings), dict(ours.start_args), {},
        )  # fmt: skip
        if not self._hidden:
            self.open()

    def open(self, address: str = "") -> bool:
        """Open the window again, in one of its pages. Return False if there was one."""
        from nicegui.native import native, native_mode

        if self.is_open or self._leaving:
            return False
        while not native.method_queue.empty():  # what was asked to the one before
            native.method_queue.get(timeout=1)
        self._arguments[WINDOW_ARGS]["maximized"] = self.is_large()
        start = self._arguments[START_ARGS]
        if "args" in start:
            start["args"] = (*start["args"][:1], address)
        self._process = native.SPAWN_CONTEXT.Process(
            target=native_mode._open_window, args=self._arguments, daemon=True
        )
        self._process.start()
        polite.release(self._process.sentinel)
        Thread(target=self._watch, args=(self._process,), daemon=True).start()
        return True

    def _watch(self, process: multiprocessing.Process) -> None:
        process.join()
        if self._leaving or not self._stays():
            self._end()
        else:
            self.closed()

    def _end(self) -> None:
        from nicegui import core

        core.stop_and_exit()

    def leave(self) -> None:
        """Close the program, also if it has no window."""
        from nicegui import app

        self._leaving = True
        if self.is_open:
            app.native.main_window.destroy()
        else:
            Thread(target=self._end, daemon=True).start()


class Tray:
    """The icon next to the clock, only while there is no window."""

    def __init__(self, picture: Path, show: Callable[[], None], leave: Callable[[], None]) -> None:
        import pystray
        from PIL import Image

        items = (
            pystray.MenuItem("Abrir Facefinder", lambda: show(), default=True),
            pystray.MenuItem("Cerrar del todo", lambda: leave()),
        )
        with Image.open(picture) as image:
            self._icon = pystray.Icon(
                "Facefinder", image.convert("RGBA"), "Facefinder", pystray.Menu(*items)
            )
        self._icon.run_detached(lambda icon: None)  # not seen until it is asked for

    def set(self, seen: bool) -> None:
        """Show it or not."""
        self._icon.visible = seen

    def say(self, text: str) -> None:
        """Tell something in a corner of the screen."""
        self._icon.notify(text, "Facefinder")


def give_back() -> None:
    """Let Windows use the memory that the program does not need while nobody looks at it."""
    if sys.platform == "win32":
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p] + [ctypes.c_size_t] * 2
        kernel.SetProcessWorkingSetSize(kernel.GetCurrentProcess(), -1, -1)
