"""Уведомления оператора: тихий тост через иконку в трее + звук (опционально)."""
from __future__ import annotations

import io
import logging
import math
import struct
import threading
import wave
from typing import Any

logger = logging.getLogger("screeb.notify")

_TONE_LOCK = threading.Lock()
_TONE_BYTES: bytes | None = None


def _build_tone() -> bytes:
    """Короткий двухтональный WAV-сигнал (880 → 1175 Гц), генерируется один раз."""
    rate = 44100
    segments = ((880.0, 0.12), (1174.66, 0.16))
    samples = bytearray()
    for freq, secs in segments:
        count = int(rate * secs)
        fade = max(1, int(rate * 0.012))
        for i in range(count):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i >= count - fade:
                env = (count - i) / fade
            value = int(15000 * env * math.sin(2.0 * math.pi * freq * (i / rate)))
            samples += struct.pack("<h", value)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(samples))
    return buffer.getvalue()


def _tone_bytes() -> bytes:
    global _TONE_BYTES
    with _TONE_LOCK:
        if _TONE_BYTES is None:
            _TONE_BYTES = _build_tone()
        return _TONE_BYTES


def _play_tone() -> None:
    """Проиграть сигнал через стандартное аудиоустройство Windows.

    winsound.Beep на современных системах часто уходит на системный динамик
    или молчит, поэтому основной способ — PlaySound с собственным WAV
    (SND_MEMORY): звук идёт через обычное устройство вывода Windows.
    """
    try:
        import winsound

        winsound.PlaySound(
            _tone_bytes(), winsound.SND_MEMORY | winsound.SND_NODEFAULT
        )
        return
    except Exception:
        logger.debug("PlaySound не сработал — пробую Beep", exc_info=True)
    try:
        import winsound

        winsound.Beep(1000, 150)
        return
    except Exception:
        logger.debug("Beep не сработал — пробую MessageBeep", exc_info=True)
    try:
        import winsound

        winsound.MessageBeep(winsound.MB_OK)
    except Exception:
        logger.debug("Не удалось воспроизвести звук", exc_info=True)


class Notifier:
    def __init__(self, toast: bool = True, sound: bool = False) -> None:
        self._toast = toast
        self._sound = sound
        self._tray: Any = None

    def attach_tray(self, tray: Any) -> None:
        self._tray = tray

    def configure(self, toast: bool, sound: bool) -> None:
        """Применить настройки уведомлений без перезапуска программы."""
        self._toast = bool(toast)
        self._sound = bool(sound)

    def notify(self, message: str, title: str = "Приёмник ссылок") -> None:
        # Тост сам по себе всегда без звука (TrayIcon использует NIIF_NOSOUND).
        if self._toast and self._tray is not None:
            try:
                self._tray.notify(message, title)
            except Exception:
                logger.debug("Не удалось показать тост", exc_info=True)
        if self._sound:
            self.play_sound()

    def play_sound(self) -> None:
        """Короткий сигнал (только если включена настройка «Звук»).

        Проигрывается в отдельном потоке, чтобы не задерживать обработку ссылок.
        """
        threading.Thread(target=_play_tone, name="notify-sound", daemon=True).start()
