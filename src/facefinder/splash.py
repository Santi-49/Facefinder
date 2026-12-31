"""What is seen from the moment the icon is pressed until the window is there.

It is drawn with what Windows already has, as the libraries of the program are what takes long to
load: nothing else can be imported here. If it fails, the program opens without it.
"""

import ctypes
import json
import math
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

WIDE, HIGH = 380, 176  # before the scale of the screen
USUAL = 12.0  # seconds, the first time
APP = "nicegui.Facefinder"  # as NiceGUI calls the window: with another one, they are two programs
MOST = 120  # seconds, in case nobody closes it
LONGEST = 30.0  # seconds: longer than this, something went wrong and nothing is learnt from it
LATEST = 3  # times that are looked at
TELLS = {  # what is being done, and until which of the steps of starts.py
    "program": "Abriendo el programa",
    "prepared": "Abriendo tus datos",
    "bar": "Preparando la ventana",
    "drawn": "Buscando tus fotos",
}

_now: "_Splash | None" = None


def show(folder: Path) -> None:
    """Put it on the screen, in a thread of its own. The folder says how long it took before."""
    global _now
    if sys.platform == "win32":
        _now = _Splash(folder)
        threading.Thread(target=_now.run, daemon=True, name="splash").start()


def reach(step: str) -> None:
    """Say that a step is done."""
    if _now:
        _now.done.add(step)


def close() -> None:
    """Take it out."""
    if _now:
        _now.closed.set()


def read_times(folder: Path) -> dict[str, float]:
    """Return when each step was done, in the quickest of the last times it had a window.

    With the quickest, it goes slower near the end if this time takes longer. With a slow one, the
    window would come when it has hardly begun.
    """
    found = []
    try:
        for one in json.loads((folder / "starts.json").read_text("utf-8")):
            if not one["hidden"] and "bar" in one["steps"]:
                steps = one["steps"]
                last = float(steps.get("photos", steps["bar"] * 1.2))
                found.append({step: float(steps.get(step, last)) for step in TELLS})
                found[-1]["drawn"] = last
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    found = [one for one in found[-LATEST:] if one["drawn"] <= LONGEST]
    if found:
        return min(found, key=lambda one: one["drawn"])
    return {"program": USUAL * 0.5, "prepared": USUAL * 0.6, "bar": USUAL * 0.9, "drawn": USUAL}


def tell(times: dict[str, float], done: dict[str, float], seconds: float) -> tuple[str, float]:
    """Return what is being done, and how much is done of everything. Done says when each step was.

    It moves as fast as the last time. When a step takes longer it goes slower and slower, without
    getting to the next one, so that it never goes back nor says that it has finished.
    """
    whole, before = max(times.values()) or 1, 0.0
    for step, text in TELLS.items():
        if step in done:
            before = max(before, times[step])
            continue
        lasts = max(times[step] - before, 0.5)
        began = max(done.values(), default=0.0)
        inside = max(0.0, seconds - began) / lasts
        part = inside * 0.8 if inside < 1 else 1 - 0.2 * math.exp(1 - inside)
        return text, min(0.99, (before + part * lasts) / whole)
    return text, 1.0


class _Splash:
    def __init__(self, folder: Path) -> None:
        self.done: set[str] = set()
        self._when: dict[str, float] = {}
        self.closed = threading.Event()
        self._times = read_times(folder)
        self._began = time.monotonic()
        self._said: tuple[str, int] = ("", -1)

    def run(self) -> None:
        try:
            self._draw_until_closed()
        except Exception as error:  # nobody would understand that it did not open for this
            print("There is no splash:", error, file=sys.stderr) if sys.stderr else None

    def _draw_until_closed(self) -> None:
        user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        kernel, dwm = ctypes.WinDLL("kernel32"), ctypes.WinDLL("dwmapi")
        handle, number, size = ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t
        for function, back, takes in (
            (user.DefWindowProcW, ctypes.c_ssize_t, (handle, number, size, ctypes.c_ssize_t)),
            (user.CreateWindowExW, handle, (
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                *[ctypes.c_int] * 4, handle, handle, handle, handle)),
            (user.LoadImageW, handle, (
                handle, wintypes.LPCWSTR, number, ctypes.c_int, ctypes.c_int, number)),
            (user.DrawIconEx, ctypes.c_int, (
                handle, ctypes.c_int, ctypes.c_int, handle, ctypes.c_int, ctypes.c_int, number,
                handle, number)),
            (user.BeginPaint, handle, (handle, handle)),
            (user.EndPaint, ctypes.c_int, (handle, handle)),
            (user.FillRect, ctypes.c_int, (handle, handle, handle)),
            (user.DrawTextW, ctypes.c_int, (
                handle, wintypes.LPCWSTR, ctypes.c_int, handle, number)),
            (user.InvalidateRect, ctypes.c_int, (handle, handle, ctypes.c_int)),
            (user.SetWindowPos, ctypes.c_int, (
                handle, handle, *[ctypes.c_int] * 4, number)),
            (user.ShowWindow, ctypes.c_int, (handle, ctypes.c_int)),
            (user.DestroyWindow, ctypes.c_int, (handle,)),
            (user.PeekMessageW, ctypes.c_int, (handle, handle, number, number, number)),
            (user.TranslateMessage, ctypes.c_int, (handle,)),
            (user.DispatchMessageW, ctypes.c_ssize_t, (handle,)),
            (user.GetWindow, handle, (handle, number)),
            (user.IsWindowVisible, ctypes.c_int, (handle,)),
            (user.GetWindowThreadProcessId, wintypes.DWORD, (handle, handle)),
            (gdi.CreateSolidBrush, handle, (wintypes.DWORD,)),
            (gdi.CreateFontW, handle, (*[ctypes.c_int] * 5, *[wintypes.DWORD] * 8,
                                       wintypes.LPCWSTR)),
            (gdi.CreateCompatibleDC, handle, (handle,)),
            (gdi.CreateCompatibleBitmap, handle, (handle, ctypes.c_int, ctypes.c_int)),
            (gdi.SelectObject, handle, (handle, handle)),
            (gdi.DeleteObject, ctypes.c_int, (handle,)),
            (gdi.DeleteDC, ctypes.c_int, (handle,)),
            (gdi.GetStockObject, handle, (ctypes.c_int,)),
            (gdi.RoundRect, ctypes.c_int, (handle, *[ctypes.c_int] * 6)),
            (gdi.SetBkMode, ctypes.c_int, (handle, ctypes.c_int)),
            (gdi.SetTextColor, wintypes.DWORD, (handle, wintypes.DWORD)),
            (gdi.BitBlt, ctypes.c_int, (
                handle, *[ctypes.c_int] * 4, handle, ctypes.c_int, ctypes.c_int, wintypes.DWORD)),
            (kernel.GetModuleHandleW, handle, (wintypes.LPCWSTR,)),
            (dwm.DwmSetWindowAttribute, ctypes.c_long, (
                handle, wintypes.DWORD, handle, wintypes.DWORD)),
        ):  # fmt: skip
            function.restype, function.argtypes = back, takes
        try:  # sharp in a screen with scale. Only for this thread
            user.SetThreadDpiAwarenessContext.argtypes = [handle]
            user.SetThreadDpiAwarenessContext(handle(-4))
            scale = user.GetDpiForSystem() / 96
        except AttributeError:  # before Windows 10
            scale = 1.0

        def px(value: float) -> int:
            return round(value * scale)

        from . import window  # it only has what Windows gives

        dark = window.is_dark()
        paper, ink, mute, soft, accent = (
            window.to_number(colour)
            for colour in (
                ("#181c25", "#eceff6", "#a2abbd", "#343b4a", "#8fb0ff") if dark
                else ("#ffffff", "#161b26", "#5a6275", "#eff2f7", "#2450c8")
            )
        )  # fmt: skip
        brushes = {one: gdi.CreateSolidBrush(one) for one in (paper, soft, accent)}
        fonts = [
            gdi.CreateFontW(-px(high), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
            for high, weight in ((23, 600), (14, 400))
        ]
        picture = str(Path(__file__).parent / "static" / "facefinder.ico")
        icon = user.LoadImageW(None, picture, 1, px(44), px(44), 0x10)
        wide, high = px(WIDE), px(HIGH)

        class Paint(ctypes.Structure):
            _fields_ = [
                ("dc", handle), ("erase", ctypes.c_int), ("place", wintypes.RECT),
                ("restore", ctypes.c_int), ("update", ctypes.c_int), ("kept", ctypes.c_byte * 32),
            ]  # fmt: skip

        def draw(dc: int) -> None:
            text, share = self._said[0], self._said[1] / 100
            user.FillRect(dc, ctypes.byref(wintypes.RECT(0, 0, wide, high)), brushes[paper])
            user.DrawIconEx(dc, px(28), px(28), icon, px(44), px(44), 0, None, 3)
            gdi.SetBkMode(dc, 1)
            for font, colour, words, box, how in (
                (fonts[0], ink, "Facefinder", (88, 28, WIDE - 28, 72), 0x24),
                (fonts[1], mute, f"{text}…", (28, 100, WIDE - 80, 124), 0x24),
                (fonts[1], mute, f"{self._said[1]} %", (WIDE - 90, 100, WIDE - 28, 124), 0x26),
            ):
                gdi.SelectObject(dc, font)
                gdi.SetTextColor(dc, colour)
                place = wintypes.RECT(*map(px, box))
                user.DrawTextW(dc, words, -1, ctypes.byref(place), how)
            gdi.SelectObject(dc, gdi.GetStockObject(8))  # without an edge
            for brush, end in ((soft, 1.0), (accent, share)):
                gdi.SelectObject(dc, brushes[brush])
                right = px(28) + max(px(8), round(px(WIDE - 56) * end))
                gdi.RoundRect(dc, px(28), px(134), right, px(142), px(8), px(8))

        kind = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, handle, number, size, ctypes.c_ssize_t)

        @kind
        def answer(here, message, one, other) -> int:
            if message == 0x000F:  # it has to be drawn, first out of the screen: it does not blink
                paint = Paint()
                dc = user.BeginPaint(here, ctypes.byref(paint))
                aside = gdi.CreateCompatibleDC(dc)
                sheet = gdi.CreateCompatibleBitmap(dc, wide, high)
                before = gdi.SelectObject(aside, sheet)
                draw(aside)
                gdi.BitBlt(dc, 0, 0, wide, high, aside, 0, 0, 0x00CC0020)
                gdi.SelectObject(aside, before)
                gdi.DeleteObject(sheet)
                gdi.DeleteDC(aside)
                user.EndPaint(here, ctypes.byref(paint))
                return 0
            if message == 0x0014:
                return 1
            return user.DefWindowProcW(here, message, one, other)

        class Class(ctypes.Structure):
            _fields_ = [
                ("style", number), ("answer", kind), ("a", ctypes.c_int), ("b", ctypes.c_int),
                ("program", handle), ("icon", handle), ("cursor", handle), ("back", handle),
                ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR),
            ]  # fmt: skip

        shell = ctypes.WinDLL("shell32")
        shell.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
        shell.SetCurrentProcessExplicitAppUserModelID(APP)
        ours = kernel.GetModuleHandleW(None)
        style = Class(0x00020000, answer, 0, 0, ours, icon, None, None, None, "FacefinderSplash")
        user.RegisterClassW(ctypes.byref(style))
        left = (user.GetSystemMetrics(0) - wide) // 2
        top = (user.GetSystemMetrics(1) - high) // 2
        self._look()
        # In the task bar and without a frame
        here = user.CreateWindowExW(0x00040000, style.name, "Facefinder", 0x80000000, left, top,
                                    wide, high, None, None, ours, None)  # fmt: skip
        if not here:
            return
        round_ = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(here, 33, ctypes.byref(round_), 4)
        user.ShowWindow(here, 5)
        message = wintypes.MSG()
        end = self._began + MOST
        while not self.closed.is_set() and time.monotonic() < end:
            while user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                user.TranslateMessage(ctypes.byref(message))
                user.DispatchMessageW(ctypes.byref(message))
            if self._look():
                user.InvalidateRect(here, None, 0)
            # Over our own window, which is empty at first, but never over another program
            if window := self._find_over(user, here):
                before = user.GetWindow(window, 3)  # the one over it, or none
                user.SetWindowPos(here, before, 0, 0, 0, 0, 0x0013)
            self.closed.wait(0.06)
        user.DestroyWindow(here)
        for one in (*brushes.values(), *fonts):
            gdi.DeleteObject(one)

    def _find_over(self, user, here: int) -> int | None:
        """Return our own window, if it is over this one."""
        ours, found = _children(), []
        kind = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

        @kind
        def see(window: int, _: int) -> int:  # from the top to the bottom
            owner = wintypes.DWORD()
            user.GetWindowThreadProcessId(window, ctypes.byref(owner))
            if owner.value in ours and user.IsWindowVisible(window):
                found.append(window)
            return int(not found and window != here)

        if ours:
            user.EnumWindows(see, None)
        return found[0] if found else None

    def _look(self) -> bool:
        """See how it goes. Return whether there is something else to say."""
        seconds = time.monotonic() - self._began
        for step in list(self.done):
            self._when.setdefault(step, seconds)
        text, share = tell(self._times, self._when, seconds)
        before = self._said
        self._said = text, max(before[1], round(share * 100), 1)
        return before != self._said


def _children() -> set[int]:
    if "multiprocessing" not in sys.modules:
        return set()
    from multiprocessing import process

    return {child.pid for child in list(process._children)}
