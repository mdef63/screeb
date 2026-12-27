import threading
import time

import pytest

from app.triggers import ClipboardWatcher, parse_hotkey
from app.winapi import ClipboardSuppressor

URL = "https://crm.company.local/tickets/AB-12345"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("F9", (0, 0x78)),
        ("f1", (0, 0x70)),
        ("Ctrl+Alt+L", (0x0002 | 0x0001, 0x4C)),
        ("ctrl+shift+s", (0x0006, 0x53)),
        ("Win+Enter", (0x0008, 0x0D)),
    ],
)
def test_parse_hotkey(text, expected):
    assert parse_hotkey(text) == expected


@pytest.mark.parametrize("bad", ["", "   ", "Ctrl+", "Ctrl+Alt", "+F9", "Foo+Bar", "F25"])
def test_parse_hotkey_invalid(bad):
    with pytest.raises(ValueError):
        parse_hotkey(bad)


def test_suppressor_nested():
    suppressor = ClipboardSuppressor()
    assert not suppressor.is_suppressed()
    with suppressor.suppressed():
        assert suppressor.is_suppressed()
        with suppressor.suppressed():
            assert suppressor.is_suppressed()
        assert suppressor.is_suppressed()
    assert not suppressor.is_suppressed()


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_clipboard_watcher_baseline_changes_and_suppression():
    lock = threading.Lock()
    state = {"text": "старое значение"}
    received: list[str] = []
    suppressor = ClipboardSuppressor()

    def fake_clipboard() -> str:
        with lock:
            return state["text"]

    watcher = ClipboardWatcher(
        on_text=received.append,
        poll_ms=20,
        suppressor=suppressor,
        read_text=fake_clipboard,
    )
    watcher.start()
    try:
        time.sleep(0.08)  # даём снять базовое значение буфера
        assert received == []  # то, что было в буфере до запуска, не обрабатывается

        with lock:
            state["text"] = "просто текст"
        assert _wait_until(lambda: received == ["просто текст"])

        # изменения во время подавления (наша же эмуляция) игнорируются
        with suppressor.suppressed():
            with lock:
                state["text"] = "скрытое"
            time.sleep(0.1)
        with lock:
            state["text"] = URL
        assert _wait_until(lambda: len(received) == 2)
        assert received == ["просто текст", URL]
    finally:
        watcher.stop()
        watcher.join(timeout=2.0)
        assert not watcher.is_alive()
