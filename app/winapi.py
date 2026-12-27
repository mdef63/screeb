"""Локальные средства Windows: активное окно, буфер обмена, эмуляция Ctrl+L/Ctrl+C.

Только Win32 API через ctypes: никаких сетевых вызовов и никакого доступа
к API/профилю браузера.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Iterator

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

VK_CONTROL = 0x11
VK_ESCAPE = 0x1B
VK_L = 0x4C
VK_C = 0x43
KEYEVENTF_KEYUP = 0x0002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# --------------------------------------------------------------------- прототипы
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]
user32.keybd_event.restype = None

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE,
    wt.DWORD,
    wt.LPWSTR,
    ctypes.POINTER(wt.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL

user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wt.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wt.BOOL
user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
user32.IsClipboardFormatAvailable.restype = wt.BOOL
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.CountClipboardFormats.argtypes = []
user32.CountClipboardFormats.restype = ctypes.c_int

kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = wt.LPVOID
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.restype = wt.HGLOBAL


# --------------------------------------------------------------------- окна
@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    pid: int
    process: str
    title: str


def _process_name(pid: int) -> str:
    if not pid:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.lower()
    finally:
        kernel32.CloseHandle(handle)
    return ""


def get_window_info(hwnd: int) -> WindowInfo:
    hwnd = int(hwnd or 0)
    if not hwnd:
        return WindowInfo(0, 0, "", "")
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
    length = user32.GetWindowTextLengthW(wt.HWND(hwnd))
    buf = ctypes.create_unicode_buffer(max(0, length) + 2)
    user32.GetWindowTextW(wt.HWND(hwnd), buf, len(buf))
    return WindowInfo(hwnd=hwnd, pid=pid.value, process=_process_name(pid.value), title=buf.value)


def get_foreground_window_info() -> WindowInfo:
    hwnd = user32.GetForegroundWindow()
    return get_window_info(int(hwnd or 0))


def is_browser_process(process: str, allowed_browsers: tuple[str, ...] | list[str]) -> bool:
    process = (process or "").lower()
    return bool(process) and process in {b.lower() for b in allowed_browsers}


# --------------------------------------------------------------------- буфер обмена
def _open_clipboard(retries: int = 6, delay: float = 0.012) -> bool:
    for _ in range(max(1, retries)):
        if user32.OpenClipboard(None):
            return True
        time.sleep(delay)
    return False


def clipboard_get_text(retries: int = 6, delay: float = 0.012) -> str | None:
    """Текст из буфера обмена или None (пусто / не текст / не удалось открыть)."""
    for _ in range(max(1, retries)):
        if user32.OpenClipboard(None):
            try:
                if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                    return None
                handle = user32.GetClipboardData(CF_UNICODETEXT)
                if not handle:
                    return None
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return None
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        time.sleep(delay)
    return None


def clipboard_has_data() -> bool:
    """Есть ли в буфере обмена хоть какие-то данные (любой формат)."""
    if not _open_clipboard():
        return True  # не смогли проверить — считаем, что данные есть
    try:
        return user32.CountClipboardFormats() > 0
    finally:
        user32.CloseClipboard()


def clipboard_set_text(text: str | None) -> bool:
    """Положить текст в буфер обмена. text=None — очистить буфер."""
    if not _open_clipboard():
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        if text is None:
            return True
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


# --------------------------------------------------------------------- клавиатура
def _press_key(vk: int) -> None:
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.01)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def _combo(modifier: int, key: int) -> None:
    user32.keybd_event(modifier, 0, 0, 0)
    time.sleep(0.01)
    user32.keybd_event(key, 0, 0, 0)
    time.sleep(0.01)
    user32.keybd_event(key, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.01)
    user32.keybd_event(modifier, 0, KEYEVENTF_KEYUP, 0)


def send_copy_address_bar_keystrokes() -> None:
    """Имитировать Ctrl+L → Ctrl+C → Esc (fallback, если UIA не прочитал адрес)."""
    _combo(VK_CONTROL, VK_L)
    time.sleep(0.12)
    _combo(VK_CONTROL, VK_C)
    time.sleep(0.18)
    _press_key(VK_ESCAPE)
    time.sleep(0.05)


# --------------------------------------------------------------------- подавление T3
class ClipboardSuppressor:
    """Флаг «буфер сейчас меняет сама программа» для наблюдателя T3."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._depth = 0

    @contextmanager
    def suppressed(self) -> Iterator[None]:
        with self._lock:
            self._depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._depth = max(0, self._depth - 1)

    def is_suppressed(self) -> bool:
        with self._lock:
            return self._depth > 0


def emulate_copy_current_url(
    suppressor: ClipboardSuppressor, grace_seconds: float = 0.0
) -> str | None:
    """Fallback: скопировать URL активной вкладки через Ctrl+L/Ctrl+C/Esc.

    Старый текст буфера возвращается на место. Если в буфере были нетекстовые
    данные, восстановить их нельзя — тогда в буфере останется скопированный URL
    (наблюдатель T3 это изменение проигнорирует из-за suppressor).
    grace_seconds — пауза перед снятием подавления, чтобы наблюдатель T3 успел
    увидеть восстановленный буфер и не принял его за новое копирование.
    """
    with suppressor.suppressed():
        old_text = clipboard_get_text()
        had_data = clipboard_has_data()
        send_copy_address_bar_keystrokes()
        url = clipboard_get_text()
        try:
            if old_text is not None:
                clipboard_set_text(old_text)
            elif not had_data:
                clipboard_set_text(None)
        except Exception:
            pass
        if grace_seconds > 0:
            time.sleep(grace_seconds)
    return url
