"""Иконка в системном трее и меню (pystray + Pillow)."""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw
import pystray

from .config import SettingsValues

logger = logging.getLogger("screeb.tray")

# Флаги NOTIFYICONDATAW.dwInfoFlags для тихого тоста Windows.
NIIF_INFO = 0x00000001
NIIF_NOSOUND = 0x00000010


def make_icon_image(size: int = 64) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, size - 3, size - 3), radius=14, fill=(37, 99, 235, 255))
    draw.line([(16, 33), (27, 44), (48, 20)], fill=(255, 255, 255, 255), width=7, joint="curve")
    return image


class TrayIcon:
    """Иконка в трее. start() не блокирует; stop() останавливает иконку."""

    def __init__(
        self,
        *,
        config_path: Path,
        output_file: Path,
        get_status: Callable[[], str],
        on_exit: Callable[[], None],
        get_settings: Callable[[], SettingsValues] | None = None,
        apply_settings: Callable[[SettingsValues], str | None] | None = None,
    ) -> None:
        self._config_path = Path(config_path)
        self._output_file = Path(output_file)
        self._get_status = get_status
        self._on_exit = on_exit
        self._get_settings = get_settings
        self._apply_settings = apply_settings
        self._settings_lock = threading.Lock()
        self._settings_open = False
        self._icon: pystray.Icon | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)

    # ------------------------------------------------------------------ управление
    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=5.0)

    def stop(self) -> None:
        icon = self._icon
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    def notify(self, message: str, title: str = "Приёмник ссылок") -> None:
        """Показать тост без системного звука Windows.

        pystray вызывает Shell_NotifyIcon с dwInfoFlags=0, из-за чего Windows
        сам проигрывает звук уведомления (даже если «Звук при сохранении»
        выключен). Поэтому показываем тост через тот же pystray, но с
        NIIF_NOSOUND; звук при необходимости добавляет Notifier.
        """
        icon = self._icon
        if icon is None:
            return
        try:
            from pystray import _win32

            message_fn = getattr(icon, "_message", None)
            if message_fn is not None:
                message_fn(
                    _win32.win32.NIM_MODIFY,
                    _win32.win32.NIF_INFO,
                    szInfo=message,
                    szInfoTitle=title,
                    dwInfoFlags=NIIF_INFO | NIIF_NOSOUND,
                )
                return
        except Exception:
            logger.debug(
                "Тихий тост не сработал — показываю обычный тост", exc_info=True
            )
        icon.notify(message, title)

    # ------------------------------------------------------------------ внутри потока
    def _run(self) -> None:
        try:
            items = [pystray.MenuItem("Статус", self._on_status, default=True)]
            if self._get_settings is not None and self._apply_settings is not None:
                items.append(pystray.MenuItem("Настройки…", self._on_settings))
            items.extend(
                [
                    pystray.MenuItem("Открыть links.txt", self._on_open_output),
                    pystray.MenuItem("Открыть config.yaml", self._on_open_config),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem("Выход", self._on_exit_item),
                ]
            )
            menu = pystray.Menu(*items)
            icon = pystray.Icon("screeb", make_icon_image(), "Приёмник ссылок", menu)
            self._icon = icon

            def _setup(ic: pystray.Icon) -> None:
                ic.visible = True
                self._ready.set()

            icon.run(setup=_setup)
        except Exception:
            logger.exception("Трей: не удалось запустить иконку")
            self._ready.set()

    def _on_status(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        try:
            self.notify(self._get_status(), "Приёмник ссылок")
        except Exception:
            pass

    def _on_settings(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        """Открыть окно настроек в отдельном потоке (Tk не любит чужие потоки)."""
        get_values = self._get_settings
        apply_values = self._apply_settings
        if get_values is None or apply_values is None:
            return
        with self._settings_lock:
            if self._settings_open:
                return
            self._settings_open = True

        def run_dialog() -> None:
            try:
                from .settings_ui import show_settings_dialog

                show_settings_dialog(
                    get_values,
                    apply_values,
                    config_path=str(self._config_path),
                )
            except Exception:
                logger.exception("Трей: не удалось открыть окно настроек")
                try:
                    self.notify(
                        "Не удалось открыть окно настроек — подробности в журнале"
                    )
                except Exception:
                    pass
            finally:
                with self._settings_lock:
                    self._settings_open = False

        threading.Thread(target=run_dialog, name="settings-ui", daemon=True).start()

    def _on_open_output(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        try:
            # Файл мог быть удалён или ещё не создан (записей пока не было) —
            # создаём пустой, чтобы пункт меню всегда открывал links.txt.
            self._output_file.parent.mkdir(parents=True, exist_ok=True)
            if not self._output_file.exists():
                with open(self._output_file, "a", encoding="utf-8", newline=""):
                    pass
            os.startfile(str(self._output_file))  # type: ignore[attr-defined]
        except Exception:
            logger.warning("Трей: не удалось открыть %s", self._output_file)

    def _on_open_config(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        try:
            os.startfile(str(self._config_path))  # type: ignore[attr-defined]
        except Exception:
            logger.warning("Трей: не удалось открыть %s", self._config_path)

    def _on_exit_item(self, icon: pystray.Icon, item: pystray.MenuItem) -> None:
        # Не останавливаем иконку из её же callback-потока: просим приложение
        # завершиться, а иконку остановит главный поток в _shutdown().
        threading.Thread(target=self._on_exit, name="tray-exit", daemon=True).start()
