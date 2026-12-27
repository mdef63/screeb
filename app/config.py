"""Загрузка и валидация config.yaml."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_NAME = "config.yaml"
# По умолчанию работает только с Яндекс Браузером (browser.exe).
DEFAULT_ALLOWED_BROWSERS = ("browser.exe",)
DEFAULT_KEEP_DAYS = 1
VALID_AUTO_FALLBACKS = ("notify", "emulate", "off")
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class ConfigError(Exception):
    """Ошибка в файле конфигурации."""


@dataclass(frozen=True)
class TriggersConfig:
    auto_uia: bool = True
    auto_poll_ms: int = 1200
    auto_debounce_ms: int = 250
    auto_fallback: str = "notify"
    hotkey: str = "F9"
    clipboard_watch: bool = True
    clipboard_poll_ms: int = 300
    allowed_browsers: tuple[str, ...] = DEFAULT_ALLOWED_BROWSERS


@dataclass(frozen=True)
class LinkConfig:
    url_regex: str
    save_url_template: str = "{url}"
    example: str = ""


@dataclass(frozen=True)
class OutputConfig:
    file: str = "links.txt"
    line_format: str = "№{number} {timestamp}  {url}"
    timestamp_format: str = "%d.%m %H:%M:%S"
    keep_days: int = DEFAULT_KEEP_DAYS


@dataclass(frozen=True)
class NotificationsConfig:
    toast: bool = True
    sound: bool = False


@dataclass(frozen=True)
class LoggingConfig:
    file: str = "logs/monitor.log"
    level: str = "INFO"


@dataclass(frozen=True)
class SettingsValues:
    """Настройки, которые можно менять в окне настроек программы."""

    toast: bool = True
    sound: bool = False
    auto_uia: bool = True
    clipboard_watch: bool = True
    hotkey: str = "F9"
    keep_days: int = DEFAULT_KEEP_DAYS


@dataclass(frozen=True)
class AppConfig:
    base_dir: Path
    config_path: Path
    triggers: TriggersConfig
    link: LinkConfig
    output: OutputConfig
    notifications: NotificationsConfig
    logging: LoggingConfig
    url_re: re.Pattern[str] = field(repr=False)

    @property
    def output_file(self) -> Path:
        return (self.base_dir / self.output.file).resolve()

    @property
    def seen_file(self) -> Path:
        return self.base_dir / "data" / "seen.json"

    @property
    def lock_file(self) -> Path:
        return self.base_dir / "data" / "app.lock"

    @property
    def log_file(self) -> Path:
        return (self.base_dir / self.logging.file).resolve()


def default_config_path() -> Path:
    """config.yaml рядом с exe (в собранной программе) или с проектом."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / DEFAULT_CONFIG_NAME
    return Path(__file__).resolve().parent.parent / DEFAULT_CONFIG_NAME


def _extract_bundled_config(dest: Path) -> bool:
    """Создать config.yaml рядом с exe из шаблона, вшитого в сборку.

    Нужна только в собранном exe: при первом запуске в пустой папке рядом с
    программой появляется config.yaml, который можно править. Если файл уже
    есть, он никогда не перезаписывается.
    """
    if dest.exists():
        return True
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return False
    template = Path(meipass) / DEFAULT_CONFIG_NAME
    if not template.is_file():
        return False
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(template, tmp)
        os.replace(tmp, dest)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"Раздел '{name}' должен быть словарём (key: value)")
    return value


def _positive_int(mapping: dict[str, Any], key: str, default: int, section: str) -> int:
    value = mapping.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{section}.{key}: ожидается положительное целое число")
    return value


def _non_negative_int(mapping: dict[str, Any], key: str, default: int, section: str) -> int:
    value = mapping.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"{section}.{key}: ожидается целое число >= 0")
    return value


def _bool(mapping: dict[str, Any], key: str, default: bool, section: str) -> bool:
    value = mapping.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{section}.{key}: ожидается true или false")
    return value


def _str(mapping: dict[str, Any], key: str, default: str, section: str) -> str:
    value = mapping.get(key, default)
    if not isinstance(value, str):
        raise ConfigError(f"{section}.{key}: ожидается строка")
    return value


def load_config(path: str | Path | None = None) -> AppConfig:
    """Прочитать config.yaml, проверить значения и вернуть AppConfig."""
    if path is not None:
        config_path = Path(path).resolve()
    else:
        config_path = default_config_path()
        if getattr(sys, "frozen", False):
            _extract_bundled_config(config_path)
    if not config_path.exists():
        raise ConfigError(f"Файл конфигурации не найден: {config_path}")
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Не удалось разобрать YAML: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Не удалось прочитать {config_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("Корень config.yaml должен быть словарём")

    t_raw = _section(raw, "triggers")
    triggers = TriggersConfig(
        auto_uia=_bool(t_raw, "auto_uia", True, "triggers"),
        auto_poll_ms=_positive_int(t_raw, "auto_poll_ms", 1200, "triggers"),
        auto_debounce_ms=_non_negative_int(t_raw, "auto_debounce_ms", 250, "triggers"),
        auto_fallback=_str(t_raw, "auto_fallback", "notify", "triggers").lower(),
        hotkey=_str(t_raw, "hotkey", "F9", "triggers").strip(),
        clipboard_watch=_bool(t_raw, "clipboard_watch", True, "triggers"),
        clipboard_poll_ms=_positive_int(t_raw, "clipboard_poll_ms", 300, "triggers"),
        allowed_browsers=_browser_list(t_raw.get("allowed_browsers")),
    )
    if triggers.auto_fallback not in VALID_AUTO_FALLBACKS:
        raise ConfigError(
            "triggers.auto_fallback: допустимо notify | emulate | off, "
            f"получено {triggers.auto_fallback!r}"
        )

    l_raw = _section(raw, "link")
    url_regex = _str(l_raw, "url_regex", "", "link").strip()
    if not url_regex:
        raise ConfigError("link.url_regex: не задан шаблон ссылки на обращение")
    try:
        url_re = re.compile(url_regex)
    except re.error as exc:
        raise ConfigError(f"link.url_regex: некорректное регулярное выражение: {exc}") from exc
    if "id" not in url_re.groupindex:
        raise ConfigError("link.url_regex: нужна именованная группа (?P<id>...)")
    save_url_template = _str(l_raw, "save_url_template", "{url}", "link").strip()
    if not save_url_template:
        raise ConfigError("link.save_url_template: не задан шаблон сохраняемой ссылки")
    if "{id}" not in save_url_template and "{url}" not in save_url_template:
        raise ConfigError("link.save_url_template: должен содержать {id} или {url}")
    try:
        save_url_template.format(
            id="AB-1", url="https://example.test/tickets/AB-1"
        )
    except (KeyError, IndexError, ValueError) as exc:
        raise ConfigError(f"link.save_url_template: неверный шаблон: {exc}") from exc
    link = LinkConfig(
        url_regex=url_regex,
        save_url_template=save_url_template,
        example=_str(l_raw, "example", "", "link"),
    )

    o_raw = _section(raw, "output")
    output = OutputConfig(
        file=_str(o_raw, "file", "links.txt", "output").strip(),
        line_format=_str(
            o_raw, "line_format", "№{number} {timestamp}  {url}", "output"
        ),
        timestamp_format=_str(
            o_raw, "timestamp_format", "%d.%m %H:%M:%S", "output"
        ),
        keep_days=_positive_int(o_raw, "keep_days", DEFAULT_KEEP_DAYS, "output"),
    )
    if not output.file:
        raise ConfigError("output.file: путь к файлу не задан")
    if "{url}" not in output.line_format:
        raise ConfigError("output.line_format: должен содержать {url}")
    if "{timestamp}" not in output.line_format:
        raise ConfigError(
            "output.line_format: должен содержать {timestamp} — "
            "по дате в строке работает автоочистка links.txt"
        )
    if output.line_format.count("{timestamp}") != 1:
        raise ConfigError(
            "output.line_format: {timestamp} должен быть указан ровно один раз"
        )
    before_timestamp = output.line_format.split("{timestamp}", 1)[0]
    if "{url}" in before_timestamp or "{id}" in before_timestamp:
        raise ConfigError(
            "output.line_format: до {timestamp} допустимы только текст и {number}"
        )
    if before_timestamp.count("{number}") > 1:
        raise ConfigError(
            "output.line_format: {number} до {timestamp} указан несколько раз"
        )
    try:
        output.line_format.format(
            timestamp=datetime(2026, 1, 1).strftime(output.timestamp_format),
            url="https://example.test/tickets/AB-1",
            id="AB-1",
            number=1,
        )
    except (KeyError, IndexError, ValueError) as exc:
        raise ConfigError(f"output.line_format: неверный шаблон строки: {exc}") from exc
    # Формат даты должен: (1) содержать день и месяц, (2) читаться обратно тем
    # же strptime (им пользуется автоочистка; год может отсутствовать —
    # тогда он определяется по текущей дате), (3) давать строку одинаковой
    # длины для любой даты.
    ts_format = output.timestamp_format
    has_year = "%Y" in ts_format or "%y" in ts_format
    has_month = any(token in ts_format for token in ("%m", "%b", "%B"))
    has_day = any(token in ts_format for token in ("%d", "%e", "%j"))
    if not (has_month and has_day):
        raise ConfigError(
            "output.timestamp_format: формат должен содержать день и месяц "
            "(например, %d.%m %H:%M:%S или %Y-%m-%d %H:%M:%S)"
        )
    probe = datetime(2000, 12, 31, 23, 59, 59)
    other = datetime(2001, 1, 1, 0, 0, 0)
    try:
        stamp = probe.strftime(ts_format)
        other_stamp = other.strftime(ts_format)
        if has_year:
            parsed = datetime.strptime(stamp, ts_format)
        else:
            # Високосный 2000 год, чтобы не зависеть от года по умолчанию (1900)
            # и предупреждений strptime для форматов без года.
            parsed = datetime.strptime(f"2000 {stamp}", f"%Y {ts_format}")
    except ValueError as exc:
        raise ConfigError(
            f"output.timestamp_format: неверный формат даты: {exc}"
        ) from exc
    roundtrip_ok = parsed.strftime(ts_format) == stamp
    if has_year:
        date_ok = parsed.date() == probe.date()
    else:
        date_ok = (parsed.month, parsed.day) == (probe.month, probe.day)
    if not (roundtrip_ok and date_ok):
        raise ConfigError(
            "output.timestamp_format: формат должен содержать дату, которая "
            "однозначно читается обратно (например, %d.%m %H:%M:%S или "
            "%Y-%m-%d %H:%M:%S)"
        )
    if len(stamp) != len(other_stamp):
        raise ConfigError(
            "output.timestamp_format: формат должен давать строку одинаковой "
            "длины для любой даты (нужен для автоочистки links.txt)"
        )

    n_raw = _section(raw, "notifications")
    notifications = NotificationsConfig(
        toast=_bool(n_raw, "toast", True, "notifications"),
        sound=_bool(n_raw, "sound", False, "notifications"),
    )

    g_raw = _section(raw, "logging")
    log_level = _str(g_raw, "level", "INFO", "logging").upper()
    if log_level not in VALID_LOG_LEVELS:
        raise ConfigError(
            f"logging.level: допустимо {' | '.join(VALID_LOG_LEVELS)}, получено {log_level!r}"
        )
    logging_cfg = LoggingConfig(
        file=_str(g_raw, "file", "logs/monitor.log", "logging").strip(),
        level=log_level,
    )
    if not logging_cfg.file:
        raise ConfigError("logging.file: путь к журналу не задан")

    return AppConfig(
        base_dir=config_path.parent,
        config_path=config_path,
        triggers=triggers,
        link=link,
        output=output,
        notifications=notifications,
        logging=logging_cfg,
        url_re=url_re,
    )


def _browser_list(value: Any) -> tuple[str, ...]:
    if value is None:
        return DEFAULT_ALLOWED_BROWSERS
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError("triggers.allowed_browsers: ожидается список имён процессов")
    return tuple(v.strip().lower() for v in value)


# --------------------------------------------------------------------- окно настроек
def settings_from_config(config: AppConfig) -> SettingsValues:
    """Текущие значения для окна настроек."""
    return SettingsValues(
        toast=config.notifications.toast,
        sound=config.notifications.sound,
        auto_uia=config.triggers.auto_uia,
        clipboard_watch=config.triggers.clipboard_watch,
        hotkey=config.triggers.hotkey,
        keep_days=config.output.keep_days,
    )


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    # JSON-строка — корректный YAML-скаляр в двойных кавычках.
    return json.dumps(str(value), ensure_ascii=False)


def _set_yaml_value(text: str, section: str, key: str, formatted: str) -> str:
    """Заменить (или добавить) section.key, сохранив остальной текст и комментарии."""
    newline = "\r\n" if "\r\n" in text else "\n"
    ends_with_newline = text.endswith(("\n", "\r"))
    lines = text.splitlines()

    section_re = re.compile(rf"^{re.escape(section)}\s*:(?:\s*#.*)?$")
    sec_start = next(
        (i for i, line in enumerate(lines) if section_re.match(line)), None
    )
    if sec_start is None:
        while lines and not lines[-1].strip():
            lines.pop()
        if lines:
            lines.append("")
        lines.append(f"{section}:")
        lines.append(f"  {key}: {formatted}")
        return newline.join(lines) + newline

    sec_end = len(lines)
    for j in range(sec_start + 1, len(lines)):
        stripped = lines[j].strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not lines[j][0].isspace():
            sec_end = j
            break

    key_re = re.compile(rf"^(\s+){re.escape(key)}\s*:\s*(.*)$")
    indent = "  "
    for j in range(sec_start + 1, sec_end):
        match = key_re.match(lines[j])
        if match:
            indent = match.group(1)
            comment_match = re.search(r"\s+#.*$", match.group(2))
            comment = comment_match.group(0) if comment_match else ""
            lines[j] = f"{indent}{key}: {formatted}{comment}"
            return newline.join(lines) + (newline if ends_with_newline else "")

    # Ключа в разделе ещё нет — вставляем после последней строки с данными.
    insert_at = sec_end
    while insert_at > sec_start + 1:
        prev = lines[insert_at - 1].strip()
        if prev and not prev.startswith("#"):
            break
        insert_at -= 1
    lines.insert(insert_at, f"{indent}{key}: {formatted}")
    return newline.join(lines) + (newline if ends_with_newline else "")


def update_config_text(text: str, values: SettingsValues) -> str:
    """Текст config.yaml с обновлёнными настройками из окна (комментарии сохраняются)."""
    updates: dict[str, dict[str, Any]] = {
        "triggers": {
            "auto_uia": values.auto_uia,
            "hotkey": values.hotkey.strip(),
            "clipboard_watch": values.clipboard_watch,
        },
        "notifications": {
            "toast": values.toast,
            "sound": values.sound,
        },
        "output": {
            "keep_days": values.keep_days,
        },
    }
    result = text
    for section, section_values in updates.items():
        for key, value in section_values.items():
            result = _set_yaml_value(result, section, key, _yaml_scalar(value))
    return result


def write_settings(config_path: str | Path, values: SettingsValues) -> None:
    """Сохранить настройки в config.yaml атомарно, сохранив комментарии."""
    if isinstance(values.keep_days, bool) or not isinstance(values.keep_days, int) or values.keep_days < 1:
        raise ConfigError("output.keep_days: срок хранения должен быть целым числом >= 1")
    path = Path(config_path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Не удалось прочитать {path}: {exc}") from exc

    new_text = update_config_text(text, values)
    try:
        parsed = yaml.safe_load(new_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Не удалось сохранить настройки: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ConfigError("Не удалось сохранить настройки: config.yaml повреждён")

    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(new_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ConfigError(f"Не удалось сохранить настройки в {path}: {exc}") from exc
