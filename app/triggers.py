"""Триггеры захвата ссылки.

T1. AutoWatcher      — Win32-события смены активного окна/заголовка + страховочный опрос.
T2. HotkeyListener   — глобальная горячая клавиша (RegisterHotKey).
T3. ClipboardWatcher — пассивное наблюдение за текстом буфера обмена.

Все триггеры только складывают сигналы/текст в общую очередь приложения;
сам захват адресной строки и запись выполняет один рабочий поток (main.py).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import threading
from typing import Callable

from .winapi import ClipboardSuppressor, clipboard_get_text

logger = logging.getLogger("screeb.triggers")

# --------------------------------------------------------------------- горячая клавиша
_MODS: dict[str, int] = {
    "ctrl": 0x0002,
    "control": 0x0002,
    "alt": 0x0001,
    "shift": 0x0004,
    "win": 0x0008,
    "windows": 0x0008,
}

_VK: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
}
for _i in range(1, 25):
    _VK[f"f{_i}"] = 0x6F + _i

MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


def parse_hotkey(hotkey: str) -> tuple[int, int]:
    """'F9' / 'Ctrl+Alt+L' → (модификаторы, виртуальный код клавиши)."""
    if not hotkey or not hotkey.strip():
        raise ValueError("пустая горячая клавиша")
    parts = [p.strip().lower() for p in hotkey.split("+")]
    if any(not p for p in parts):
        raise ValueError(f"некорректная комбинация: {hotkey!r}")
    modifiers = 0
    for part in parts[:-1]:
        if part not in _MODS:
            raise ValueError(f"неизвестный модификатор {part!r}")
        modifiers |= _MODS[part]
    key = parts[-1]
    if key in _MODS:
        raise ValueError(f"не указана основная клавиша: {hotkey!r}")
    if key in _VK:
        vk = _VK[key]
    elif len(key) == 1 and key.isascii() and key.isalnum():
        vk = ord(key.upper())
    else:
        raise ValueError(f"неизвестная клавиша {key!r}")
    return modifiers, vk


class HotkeyListener(threading.Thread):
    """Глобальная горячая клавиша. При нажатии вызывает on_press()."""

    HOTKEY_ID = 0x5C3B

    def __init__(self, hotkey: str, on_press: Callable[[], None]) -> None:
        super().__init__(name="hotkey", daemon=True)
        self._mods, self._vk = parse_hotkey(hotkey)  # ValueError — в вызывающем потоке
        self._hotkey = hotkey
        self._on_press = on_press
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self.registered = False

    def run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThreadId.restype = wt.DWORD
        user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
        user32.RegisterHotKey.restype = wt.BOOL
        user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wt.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.PostThreadMessageW.restype = wt.BOOL

        self._thread_id = int(kernel32.GetCurrentThreadId())
        msg = wt.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # создать очередь сообщений

        if not user32.RegisterHotKey(
            None, self.HOTKEY_ID, self._mods | MOD_NOREPEAT, self._vk
        ):
            err = ctypes.get_last_error()
            logger.warning(
                "Не удалось зарегистрировать горячую клавишу %s (код %s) — "
                "возможно, она занята другой программой; T2 отключён",
                self._hotkey,
                err,
            )
            self._ready.set()
            return

        self.registered = True
        self._ready.set()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    try:
                        self._on_press()
                    except Exception:
                        logger.exception("Ошибка обработчика горячей клавиши")
        finally:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)

    def wait_ready(self, timeout: float = 2.0) -> bool:
        return self._ready.wait(timeout)

    def stop(self) -> None:
        tid = self._thread_id
        if tid:
            try:
                user32 = ctypes.WinDLL("user32")
                user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
                user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass


# --------------------------------------------------------------------- буфер обмена
class ClipboardWatcher(threading.Thread):
    """Пассивно следит за текстом буфера обмена и отдаёт изменившиеся значения."""

    def __init__(
        self,
        on_text: Callable[[str], None],
        poll_ms: int = 300,
        suppressor: ClipboardSuppressor | None = None,
        read_text: Callable[[], str | None] | None = None,
    ) -> None:
        super().__init__(name="clipboard", daemon=True)
        self._on_text = on_text
        self._poll_s = max(0.02, poll_ms / 1000.0)
        self._suppressor = suppressor
        self._read = read_text or clipboard_get_text
        self._stop_event = threading.Event()

    def run(self) -> None:
        try:
            last = self._read() or None  # то, что лежало в буфере до запуска, не трогаем
        except Exception:
            last = None
        while not self._stop_event.wait(self._poll_s):
            try:
                text = self._read() or None
            except Exception:
                continue
            if text == last:
                continue
            if self._suppressor is not None and self._suppressor.is_suppressed():
                # Это изменение буфера сделала сама программа (fallback-эмуляция):
                # запоминаем и пропускаем.
                last = text
                continue
            last = text
            if text:
                try:
                    self._on_text(text)
                except Exception:
                    logger.exception("Ошибка обработчика буфера обмена")

    def stop(self) -> None:
        self._stop_event.set()


# --------------------------------------------------------------------- T1: окна/заголовки
EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_NAMECHANGE = 0x800C
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
CHILDID_SELF = 0

_WINEVENTPROC = ctypes.WINFUNCTYPE(
    None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD
)


class _WinEventHookThread(threading.Thread):
    """Поток с Win32-хуками: шлёт signal при смене активного окна/заголовка."""

    def __init__(self, on_signal: Callable[[], None]) -> None:
        super().__init__(name="winevent-hook", daemon=True)
        self._on_signal = on_signal
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._callback = None
        self._hooks: list[int] = []
        self._user32 = None

    def run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThreadId.restype = wt.DWORD
        user32.SetWinEventHook.restype = wt.HANDLE
        user32.SetWinEventHook.argtypes = [
            wt.DWORD, wt.DWORD, wt.HANDLE, _WINEVENTPROC,
            wt.DWORD, wt.DWORD, wt.DWORD,
        ]
        user32.UnhookWinEvent.argtypes = [wt.HANDLE]
        user32.UnhookWinEvent.restype = wt.BOOL
        user32.GetForegroundWindow.restype = wt.HWND
        user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.PostThreadMessageW.restype = wt.BOOL
        self._user32 = user32

        self._thread_id = int(kernel32.GetCurrentThreadId())
        msg = wt.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def _callback(hook, event, hwnd, id_object, id_child, thread_id, event_time):
            try:
                if event == EVENT_SYSTEM_FOREGROUND:
                    self._on_signal()
                elif (
                    event == EVENT_OBJECT_NAMECHANGE
                    and id_object == OBJID_WINDOW
                    and id_child == CHILDID_SELF
                    and hwnd
                    and hwnd == user32.GetForegroundWindow()
                ):
                    self._on_signal()
            except Exception:
                pass

        self._callback = _WINEVENTPROC(_callback)
        flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
        hook_fg = user32.SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND,
            None, self._callback, 0, 0, flags,
        )
        hook_title = user32.SetWinEventHook(
            EVENT_OBJECT_NAMECHANGE, EVENT_OBJECT_NAMECHANGE,
            None, self._callback, 0, 0, flags,
        )
        self._hooks = [h for h in (hook_fg, hook_title) if h]
        if not hook_fg or not hook_title:
            logger.warning(
                "WinEventHook установлены не все (%s, %s) — остаётся страховочный опрос",
                hook_fg, hook_title,
            )
        self._ready.set()
        try:
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for hook in self._hooks:
                try:
                    user32.UnhookWinEvent(hook)
                except Exception:
                    pass

    def stop(self) -> None:
        tid = self._thread_id
        user32 = self._user32
        if tid and user32 is not None:
            try:
                user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass


class AutoWatcher(threading.Thread):
    """T1: будит рабочий поток при смене активного окна/заголовка + опрос по таймеру."""

    def __init__(
        self,
        on_signal: Callable[[], None],
        poll_ms: int = 1200,
        debounce_ms: int = 250,
        use_events: bool = True,
    ) -> None:
        super().__init__(name="auto-watcher", daemon=True)
        self._on_signal = on_signal
        self._poll_s = max(0.1, poll_ms / 1000.0)
        self._debounce_s = max(0.0, debounce_ms / 1000.0)
        self._use_events = use_events
        self._wake = threading.Event()
        self._stop_event = threading.Event()
        self._hook_thread: _WinEventHookThread | None = None

    def wake(self) -> None:
        self._wake.set()

    def run(self) -> None:
        if self._use_events:
            self._hook_thread = _WinEventHookThread(self.wake)
            self._hook_thread.start()
        try:
            while not self._stop_event.is_set():
                signaled = self._wake.wait(self._poll_s)
                if self._stop_event.is_set():
                    break
                if signaled:
                    self._wake.clear()
                    if self._debounce_s > 0:
                        self._stop_event.wait(self._debounce_s)
                    self._wake.clear()
                    if self._stop_event.is_set():
                        break
                try:
                    self._on_signal()
                except Exception:
                    logger.exception("Ошибка обработчика автозахвата")
        finally:
            if self._hook_thread is not None:
                self._hook_thread.stop()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()
        if self._hook_thread is not None:
            self._hook_thread.stop()
