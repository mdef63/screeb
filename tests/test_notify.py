import io
import threading
import wave

import winsound

from app import notify as notify_module
from app.notify import Notifier


class _Tray:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def notify(self, message: str, title: str) -> None:
        self.calls.append((message, title))


def test_notifier_silent_toast_does_not_play_sound(monkeypatch):
    notifier = Notifier(toast=True, sound=False)
    tray = _Tray()
    notifier.attach_tray(tray)
    played: list[int] = []
    monkeypatch.setattr(notifier, "play_sound", lambda: played.append(1))

    notifier.notify("Сохранено: AB-1", "Приёмник ссылок")

    assert tray.calls == [("Сохранено: AB-1", "Приёмник ссылок")]
    assert played == []


def test_notifier_sound_only_when_enabled(monkeypatch):
    notifier = Notifier(toast=False, sound=True)
    tray = _Tray()
    notifier.attach_tray(tray)
    played: list[int] = []
    monkeypatch.setattr(notifier, "play_sound", lambda: played.append(1))

    notifier.notify("Сохранено: AB-1")
    assert tray.calls == []
    assert played == [1]

    notifier.configure(toast=True, sound=True)
    notifier.notify("Сохранено: AB-2")
    assert tray.calls == [("Сохранено: AB-2", "Приёмник ссылок")]
    assert played == [1, 1]

    notifier.configure(toast=True, sound=False)
    notifier.notify("Сохранено: AB-3")
    assert len(tray.calls) == 2
    assert played == [1, 1]


def test_notifier_no_toast_and_no_sound_does_nothing(monkeypatch):
    notifier = Notifier(toast=False, sound=False)
    tray = _Tray()
    notifier.attach_tray(tray)
    played: list[int] = []
    monkeypatch.setattr(notifier, "play_sound", lambda: played.append(1))

    notifier.notify("Сохранено: AB-1")
    assert tray.calls == [] and played == []


def test_build_tone_is_valid_wav():
    data = notify_module._build_tone()
    assert data.startswith(b"RIFF")
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 44100
        assert wav.getnframes() > 8000


def test_play_tone_uses_playsound_memory(monkeypatch):
    calls: list[tuple[object, int]] = []

    def fake_playsound(sound, flags):
        calls.append((sound, flags))

    def unexpected(*args, **kwargs):
        raise AssertionError("не должен вызываться при рабочем PlaySound")

    monkeypatch.setattr(winsound, "PlaySound", fake_playsound)
    monkeypatch.setattr(winsound, "Beep", unexpected)
    monkeypatch.setattr(winsound, "MessageBeep", unexpected)

    notify_module._play_tone()

    assert len(calls) == 1
    sound, flags = calls[0]
    assert isinstance(sound, bytes) and sound.startswith(b"RIFF")
    assert flags & winsound.SND_MEMORY == winsound.SND_MEMORY
    assert flags & winsound.SND_NODEFAULT == winsound.SND_NODEFAULT


def test_play_tone_falls_back_to_beep_then_message_beep(monkeypatch):
    events: list[tuple[str, object]] = []

    def broken_playsound(sound, flags):
        raise RuntimeError("нет устройства")

    def fake_beep(freq, dur):
        events.append(("beep", (freq, dur)))
        raise RuntimeError("Beep недоступен")

    def fake_message_beep(kind):
        events.append(("messagebeep", kind))

    monkeypatch.setattr(winsound, "PlaySound", broken_playsound)
    monkeypatch.setattr(winsound, "Beep", fake_beep)
    monkeypatch.setattr(winsound, "MessageBeep", fake_message_beep)

    notify_module._play_tone()

    assert [name for name, _ in events] == ["beep", "messagebeep"]
    assert events[0][1][0] > 0 and events[0][1][1] > 0
    assert events[1][1] == winsound.MB_OK


def test_play_sound_runs_in_background_thread(monkeypatch):
    called = threading.Event()
    threads: list[threading.Thread] = []

    def fake_play_tone():
        threads.append(threading.current_thread())
        called.set()

    monkeypatch.setattr(notify_module, "_play_tone", fake_play_tone)
    Notifier().play_sound()

    assert called.wait(2.0)
    assert threads and threads[0].daemon is True
    assert threads[0] is not threading.current_thread()
