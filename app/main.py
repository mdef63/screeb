"""Точка входа: очередь команд, рабочий поток, трей, блокировка, CLI."""
from __future__ import annotations

import argparse
import logging
import msvcrt
import os
import queue
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .config import (
    AppConfig,
    ConfigError,
    SettingsValues,
    load_config,
    settings_from_config,
    write_settings,
)
from .links import canonical_id, extract_ticket, normalize_url
from .logging_setup import setup_logging
from .notify import Notifier
from .processor import (
    STATUS_INVALID,
    STATUS_SAVED,
    ProcessResult,
    Processor,
)
from .storage import LinkStorage
from .triggers import AutoWatcher, ClipboardWatcher, HotkeyListener, parse_hotkey
from .winapi import (
    ClipboardSuppressor,
    emulate_copy_current_url,
    get_foreground_window_info,
    is_browser_process,
)

logger = logging.getLogger("screeb")

# Как часто проверять, не наступила ли новая дата (для автоудаления записей
# за прошлые дни). Записи всё равно чистятся перед каждой новой записью.
CLEANUP_CHECK_SECONDS = 30.0


@dataclass(frozen=True)
class Command:
    source: str  # auto | hotkey | clipboard
    payload: str | None = None


def _is_loopback_url(url: str | None) -> bool:
    """Ссылка на локальный адрес (127.0.0.1 / localhost / ::1)?"""
    if not url:
        return False
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


class App:
    def __init__(self, config: AppConfig, use_tray: bool = True) -> None:
        self.config = config
        self.use_tray = use_tray
        self.storage = LinkStorage(
            output_file=config.output_file,
            seen_file=config.seen_file,
            url_re=config.url_re,
            line_format=config.output.line_format,
            timestamp_format=config.output.timestamp_format,
            keep_days=config.output.keep_days,
        )
        self.processor = Processor(
            self.storage, config.url_re, config.link.save_url_template
        )
        self.notifier = Notifier(
            toast=config.notifications.toast, sound=config.notifications.sound
        )
        self.suppressor = ClipboardSuppressor()
        self.commands: "queue.Queue[Command | None]" = queue.Queue()
        self.stop_event = threading.Event()

        self.saved_count = 0
        self.last_saved: ProcessResult | None = None

        self._triggers: list[threading.Thread] = []
        self._worker: threading.Thread | None = None
        self._tray = None
        self._lock_handle = None
        self._shutdown_done = False
        self._last_auto_url: str | None = None
        # Последний ID тикета, сохранённый автозахватом: не даёт сохранять
        # один и тот же тикет при возврате на его вкладку. При старте
        # берётся последняя запись links.txt, чтобы не дублировать её.
        self._last_auto_ticket_id: str | None = self.storage.last_ticket_id
        self._last_uia_failure_log = 0.0
        self._last_uia_failure_notice = 0.0
        self._last_emulate_at = 0.0

    # ================================================================== запуск
    def run(self, duration: float | None = None) -> int:
        if not self._acquire_lock():
            logger.error(
                "Программа уже запущена (занят lock-файл %s)", self.config.lock_file
            )
            return 2
        exit_code = 0
        try:
            # Сразу при старте убираем из links.txt записи за прошлые даты
            # и создаём пустой файл (чтобы его можно было открыть из трея,
            # даже пока не сохранено ни одной ссылки).
            self._cleanup_old_records()
            # После стартовой очистки: если в файле уже есть текущий тикет,
            # не сохраняем его повторно при первом же опросе.
            self._last_auto_ticket_id = self.storage.last_ticket_id
            self._ensure_output_file()
            self._start_tray_if_needed()
            self._worker = threading.Thread(
                target=self._worker_loop, name="worker", daemon=True
            )
            self._worker.start()
            self._start_triggers()
            logger.info(
                "Программа запущена. Файл: %s. Известных ID: %d",
                self.config.output_file,
                self.storage.seen_count,
            )
            deadline = time.monotonic() + duration if duration else None
            next_cleanup = time.monotonic() + CLEANUP_CHECK_SECONDS
            try:
                while not self.stop_event.is_set():
                    if deadline is not None and time.monotonic() >= deadline:
                        logger.info("Истекло время --duration, остановка")
                        break
                    now = time.monotonic()
                    if now >= next_cleanup:
                        # Пока программа работает, в полночь чистим файл от
                        # записей за прошедший день (в течение 30 секунд).
                        next_cleanup = now + CLEANUP_CHECK_SECONDS
                        self._cleanup_old_records()
                    self.stop_event.wait(0.25)
            except KeyboardInterrupt:
                logger.info("Остановка по Ctrl+C")
        finally:
            self._shutdown()
        return exit_code

    def _cleanup_old_records(self) -> None:
        try:
            self.storage.prune_old()
        except Exception:
            logger.exception("Ошибка автоудаления устаревших записей")

    def _ensure_output_file(self) -> None:
        try:
            self.storage.ensure_output_file()
        except Exception:
            logger.exception("Не удалось создать файл для записей")

    def request_stop(self) -> None:
        self.stop_event.set()

    # ================================================================== триггеры
    def _start_triggers(self) -> None:
        t = self.config.triggers

        if t.auto_uia:
            watcher = AutoWatcher(
                on_signal=lambda: self.commands.put(Command("auto")),
                poll_ms=t.auto_poll_ms,
                debounce_ms=t.auto_debounce_ms,
                use_events=True,
            )
            watcher.start()
            self._triggers.append(watcher)
            logger.info(
                "T1 автозахват: вкл (опрос %d мс, debounce %d мс, fallback=%s)",
                t.auto_poll_ms,
                t.auto_debounce_ms,
                t.auto_fallback,
            )

        if t.hotkey:
            try:
                listener = HotkeyListener(
                    t.hotkey, on_press=lambda: self.commands.put(Command("hotkey"))
                )
            except ValueError as exc:
                logger.error("T2: неверная горячая клавиша %r: %s — T2 отключён", t.hotkey, exc)
            else:
                listener.start()
                listener.wait_ready(1.5)
                self._triggers.append(listener)
                if listener.registered:
                    logger.info("T2 горячая клавиша: вкл (%s)", t.hotkey)

        if t.clipboard_watch:
            watcher = ClipboardWatcher(
                on_text=lambda text: self.commands.put(Command("clipboard", text)),
                poll_ms=t.clipboard_poll_ms,
                suppressor=self.suppressor,
            )
            watcher.start()
            self._triggers.append(watcher)
            logger.info("T3 буфер обмена: вкл (опрос %d мс)", t.clipboard_poll_ms)

        if not self._triggers:
            logger.warning("Все триггеры выключены — программа ничего не будет сохранять")

    def _stop_triggers(self) -> None:
        """Остановить и дождаться все текущие потоки-триггеры."""
        triggers = self._triggers
        self._triggers = []
        for trigger in triggers:
            try:
                trigger.stop()
            except Exception:
                logger.debug("Ошибка остановки триггера", exc_info=True)
        for trigger in triggers:
            try:
                trigger.join(timeout=2.5)
            except Exception:
                logger.debug("Ошибка ожидания триггера", exc_info=True)

    # ================================================================== настройки
    def _get_ui_settings(self) -> SettingsValues:
        return settings_from_config(self.config)

    def _apply_settings(self, values: SettingsValues) -> str | None:
        """Сохранить настройки из окна в config.yaml и применить без перезапуска."""
        hotkey = values.hotkey.strip()
        if hotkey:
            try:
                parse_hotkey(hotkey)
            except ValueError as exc:
                return f"Некорректная горячая клавиша: {exc}"
        keep_days = values.keep_days
        if (
            isinstance(keep_days, bool)
            or not isinstance(keep_days, int)
            or keep_days < 1
        ):
            return "Срок хранения должен быть целым числом дней (1, 2, 3, …)"

        cleaned = SettingsValues(
            toast=bool(values.toast),
            sound=bool(values.sound),
            auto_uia=bool(values.auto_uia),
            clipboard_watch=bool(values.clipboard_watch),
            hotkey=hotkey,
            keep_days=keep_days,
        )
        try:
            write_settings(self.config.config_path, cleaned)
            new_config = load_config(self.config.config_path)
        except ConfigError as exc:
            logger.error("Не удалось сохранить настройки: %s", exc)
            return str(exc)

        old_sound = self.config.notifications.sound
        try:
            self.notifier.configure(
                new_config.notifications.toast, new_config.notifications.sound
            )
            if new_config.notifications.sound and not old_sound:
                # Включили звук в настройках — сразу даём короткий сигнал,
                # чтобы было слышно, что настройка работает.
                self.notifier.play_sound()
            if self.storage.keep_days != new_config.output.keep_days:
                removed = self.storage.set_keep_days(new_config.output.keep_days)
                logger.info(
                    "Срок хранения записей: %d дн.; удалено устаревших: %d",
                    new_config.output.keep_days,
                    removed,
                )
            self._stop_triggers()
            self.config = new_config
            self._last_auto_url = None
            self._start_triggers()
        except Exception as exc:
            logger.exception("Не удалось применить настройки")
            return f"Настройки сохранены, но не применились: {exc}"

        logger.info(
            "Настройки применены: уведомления=%s, звук=%s, автозахват=%s, "
            "буфер обмена=%s, горячая клавиша=%r, срок хранения=%d дн.",
            new_config.notifications.toast,
            new_config.notifications.sound,
            new_config.triggers.auto_uia,
            new_config.triggers.clipboard_watch,
            new_config.triggers.hotkey,
            new_config.output.keep_days,
        )
        return None

    # ================================================================== трей / lock
    def _start_tray_if_needed(self) -> None:
        if not self.use_tray:
            return
        try:
            from .tray import TrayIcon

            tray = TrayIcon(
                config_path=self.config.config_path,
                output_file=self.config.output_file,
                get_status=self._status_text,
                on_exit=self.request_stop,
                get_settings=self._get_ui_settings,
                apply_settings=self._apply_settings,
            )
            tray.start()
            self._tray = tray
            self.notifier.attach_tray(tray)
            logger.info("Иконка в трее запущена")
        except Exception:
            logger.exception("Не удалось запустить иконку в трее — продолжаю без неё")
            self._tray = None

    def _status_text(self) -> str:
        if self.last_saved is not None:
            return (
                f"За сессию сохранено: {self.saved_count}. "
                f"Последняя: {self.last_saved.ticket_id}."
            )
        return f"За сессию сохранено: {self.saved_count}. Пока пусто."

    def _acquire_lock(self) -> bool:
        path = self.config.lock_file
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(path, "a+b")
        except OSError:
            return False
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"LOCK")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            return False
        self._lock_handle = handle
        return True

    def _release_lock(self) -> None:
        handle = self._lock_handle
        self._lock_handle = None
        if handle is None:
            return
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass

    def _shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        logger.info("Завершение работы…")
        self._stop_triggers()
        tray = self._tray
        self._tray = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                logger.debug("Ошибка остановки трея", exc_info=True)
        self.commands.put(None)
        if self._worker is not None:
            self._worker.join(timeout=5.0)
        self._release_lock()
        logger.info("Остановлено. Сохранено за сессию: %d", self.saved_count)

    # ================================================================== рабочий поток
    def _worker_loop(self) -> None:
        try:
            import comtypes

            comtypes.CoInitialize()
        except Exception:
            logger.debug("COM: CoInitialize не выполнен", exc_info=True)
        try:
            while True:
                command = self.commands.get()
                if command is None:
                    break
                try:
                    self._handle_command(command)
                except Exception:
                    logger.exception("Ошибка обработки команды %s", command.source)
        finally:
            try:
                import comtypes

                comtypes.CoUninitialize()
            except Exception:
                pass

    def _handle_command(self, command: Command) -> None:
        triggers = self.config.triggers
        if command.source == "clipboard":
            # Настройки могли изменить уже после того, как сигнал попал в очередь.
            if not triggers.clipboard_watch:
                return
            if command.payload:
                self._process_candidate(command.payload, source="clipboard", manual=True)
        elif command.source == "hotkey":
            if not triggers.hotkey:
                return
            self._handle_hotkey()
        elif command.source == "auto":
            if not triggers.auto_uia:
                return
            self._handle_auto()

    def _handle_hotkey(self) -> None:
        from . import uia

        trig = self.config.triggers
        info = get_foreground_window_info()
        if not is_browser_process(info.process, trig.allowed_browsers):
            logger.info("[F9] активное окно — не браузер (%s)", info.process or "неизвестно")
            self.notifier.notify("Активное окно — не браузер")
            return
        url = uia.read_address_bar(info.hwnd)
        if not url:
            logger.info(
                "[F9] UIA не прочитал адресную строку (%s); пробую Ctrl+L/Ctrl+C",
                info.process,
            )
            url = self._emulate_copy()
        if not url:
            self.notifier.notify("Не удалось прочитать адресную строку")
            return
        self._process_candidate(url, source="hotkey", manual=True)

    def _handle_auto(self) -> None:
        from . import uia

        trig = self.config.triggers
        info = get_foreground_window_info()
        if not is_browser_process(info.process, trig.allowed_browsers):
            return

        url = uia.read_address_bar(info.hwnd)
        if not url:
            now = time.monotonic()
            if now - self._last_uia_failure_log >= 30.0:
                self._last_uia_failure_log = now
                logger.warning(
                    "[авто] UIA не прочитал адресную строку (%s, «%s»)",
                    info.process,
                    info.title[:80],
                )
            fallback = trig.auto_fallback
            if fallback == "emulate":
                if now - self._last_emulate_at < 2.0:
                    return
                self._last_emulate_at = now
                url = self._emulate_copy()
                if not url:
                    return
            else:
                if fallback == "notify" and now - self._last_uia_failure_notice >= 60.0:
                    self._last_uia_failure_notice = now
                    self.notifier.notify(
                        "Не удалось прочитать адресную строку. Нажмите F9 или скопируйте ссылку."
                    )
                return

        if url == self._last_auto_url:
            return

        normalized = normalize_url(url)
        link = extract_ticket(normalized, self.config.url_re) if normalized else None
        if link is None:
            # Не обращение (другая вкладка/сайт, список /main/online и т.п.):
            # не сохраняем и НЕ сбрасываем последний сохранённый ID тикета —
            # возврат на вкладку с тем же тикетом не создаст дубль.
            self._last_auto_url = url
            self._process_candidate(url, source="auto", manual=False)
            return

        key = canonical_id(link.id)
        if key == self._last_auto_ticket_id:
            # Тот же тикет, что уже сохранён последним (например, вернулись
            # на его вкладку после другой вкладки) — пропускаем.
            self._last_auto_url = url
            logger.debug("[auto] тикет %s уже сохранён — пропуск", link.id)
            return

        result = self._process_candidate(url, source="auto", manual=False)
        self._last_auto_url = url
        if result is not None and result.status == STATUS_SAVED:
            self._last_auto_ticket_id = key

    def _emulate_copy(self) -> str | None:
        trig = self.config.triggers
        grace = (
            2.2 * trig.clipboard_poll_ms / 1000.0 if trig.clipboard_watch else 0.0
        )
        try:
            return emulate_copy_current_url(self.suppressor, grace_seconds=grace)
        except Exception:
            logger.exception("Эмуляция копирования адресной строки не удалась")
            return None

    def _process_candidate(
        self, raw: str, source: str, manual: bool
    ) -> ProcessResult | None:
        try:
            result = self.processor.process_text(raw)
        except Exception:
            logger.exception("[%s] ошибка записи результата", source)
            self.notifier.notify("Ошибка записи в файл — подробности в журнале")
            return None

        if result.status == STATUS_SAVED:
            self.saved_count += 1
            self.last_saved = result
            logger.info("[%s] сохранено: %s | %s", source, result.ticket_id, result.line)
            self.notifier.notify(result.message)
        elif result.status == STATUS_INVALID:
            if _is_loopback_url(result.url):
                # Частая ошибка при проверке: программа запущена с рабочим
                # config.yaml (только supchat), а открыта локальная тестовая
                # CRM на 127.0.0.1 — её ссылки не подходят под url_regex.
                logger.warning(
                    "[%s] ссылка локальной тестовой CRM (%s) не подходит под "
                    "текущий config.yaml (%s). Для тестовой CRM запустите "
                    "программу с test_crm\\config.yaml: test_crm\\start_test_app.bat",
                    source,
                    result.url,
                    self.config.config_path,
                )
            else:
                logger.log(
                    logging.INFO if manual else logging.DEBUG,
                    "[%s] отклонено: не ссылка на обращение (%s)",
                    source,
                    result.url,
                )
            # В буфере обмена может оказаться любая скопированная ссылка —
            # для T3 не показываем тост, чтобы не мешать оператору.
            if manual and source != "clipboard":
                self.notifier.notify(result.message)
        else:
            # Содержимое буфера/текста в журнал не пишем (там могут быть
            # рабочие или личные данные) — только факт и длину.
            logger.debug(
                "[%s] не похоже на ссылку: текст отклонён (длина %d)",
                source,
                len(raw or ""),
            )
        return result


# ====================================================================== CLI
def _attach_parent_console() -> None:
    """Для собранного GUI-exe: подключиться к консоли, из которой запущен.

    Оконный exe не имеет собственных stdout/stderr. Если его запустили из cmd /
    PowerShell (например, с --check-url или --read-active-url), подключаемся к
    родительской консоли, чтобы вывод и --help были видны. При запуске двойным
    кликом консоли нет — просто ничего не делаем.
    """
    if not getattr(sys, "frozen", False):
        return
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        import ctypes

        if not ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
            return
        if sys.stdout is None:
            sys.stdout = open(  # type: ignore[assignment]
                "CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1
            )
        if sys.stderr is None:
            sys.stderr = open(  # type: ignore[assignment]
                "CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1
            )
    except Exception:
        pass


def _ensure_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
            except Exception:
                pass


def _report_startup_error(message: str) -> None:
    """Показать ошибку запуска в консоли, а у оконного exe без консоли — в окне."""
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    elif getattr(sys, "frozen", False):
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, message, "Приёмник ссылок — ошибка", 0x10  # MB_ICONERROR
            )
        except Exception:
            pass


def _build_parser() -> argparse.ArgumentParser:
    prog = (
        Path(sys.executable).stem
        if getattr(sys, "frozen", False)
        else "python -m app"
    )
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Приёмник ссылок на обращения: сохраняет URL из адресной строки браузера в текстовый файл.",
    )
    parser.add_argument("--config", default=None, help="путь к config.yaml (по умолчанию рядом с проектом)")
    parser.add_argument("--no-tray", action="store_true", help="запуск без иконки в трее (консольный режим)")
    parser.add_argument("--duration", type=float, default=None, metavar="СЕК", help="остановиться через N секунд (для проверки)")
    parser.add_argument("--check-url", metavar="URL", help="проверить ссылку и показать результат без записи в файл")
    parser.add_argument("--read-active-url", action="store_true", help="прочитать адресную строку активного окна и выйти (диагностика)")
    return parser


def _storage_and_processor(config: AppConfig) -> tuple[LinkStorage, Processor]:
    # Используется для --check-url: файлы не изменяются, в том числе не
    # выполняется миграция/перенумерация links.txt при чтении.
    storage = LinkStorage(
        output_file=config.output_file,
        seen_file=config.seen_file,
        url_re=config.url_re,
        line_format=config.output.line_format,
        timestamp_format=config.output.timestamp_format,
        keep_days=config.output.keep_days,
        migrate_on_load=False,
    )
    return storage, Processor(storage, config.url_re, config.link.save_url_template)


def _cmd_check_url(config: AppConfig, raw: str) -> int:
    storage, processor = _storage_and_processor(config)
    result = processor.preview_text(raw)
    print(f"Статус: {result.status}")
    print(f"Сообщение: {result.message}")
    if result.url:
        print(f"URL: {result.url}")
    if result.ticket_id:
        print(f"ID: {result.ticket_id}")
    if result.line:
        print("Строка, которая была бы добавлена:")
        print(f"  {result.line}")
    print(f"Файл: {config.output_file}")
    print("(файлы не изменялись)")
    return 0


def _cmd_read_active_url(config: AppConfig) -> int:
    from . import uia

    info = get_foreground_window_info()
    print(f"Активное окно: hwnd=0x{info.hwnd:X} процесс={info.process or '?'} заголовок={info.title!r}")
    allowed = is_browser_process(info.process, config.triggers.allowed_browsers)
    print(f"Браузер из allowed_browsers: {'да' if allowed else 'нет'}")
    url = uia.read_address_bar(info.hwnd)
    print(f"Адресная строка (UIA): {url!r}")
    if url:
        norm = normalize_url(url)
        print(f"Нормализовано: {norm!r}")
        link = extract_ticket(norm, config.url_re) if norm else None
        if link:
            print(f"Совпадение с url_regex: да, ID={link.id}")
        else:
            print("Совпадение с url_regex: нет")
    return 0


def main(argv: list[str] | None = None) -> int:
    _attach_parent_console()
    _ensure_utf8_console()
    args = _build_parser().parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        _report_startup_error(f"Ошибка конфигурации: {exc}")
        return 2

    if args.read_active_url:
        return _cmd_read_active_url(config)
    if args.check_url is not None:
        return _cmd_check_url(config, args.check_url)

    setup_logging(config.log_file, config.logging.level)
    app = App(config, use_tray=not args.no_tray)
    return app.run(duration=args.duration)
