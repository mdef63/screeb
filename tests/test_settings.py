from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from app.config import (
    ConfigError,
    SettingsValues,
    load_config,
    settings_from_config,
    update_config_text,
    write_settings,
)
from app.main import App

ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = ROOT / "config.yaml"
REGEX = r"^https://example\.test/chat/(?P<id>\d+)$"


def _write_minimal_config(tmp_path, *, triggers=None, output=None) -> Path:
    output_cfg = {
        "file": "links.txt",
        "line_format": "{timestamp}  {url}",
        "timestamp_format": "%Y-%m-%d %H:%M:%S",
    }
    if output:
        output_cfg.update(output)
    data = {
        "triggers": triggers
        if triggers is not None
        else {"auto_uia": False, "hotkey": "", "clipboard_watch": False},
        "link": {
            "url_regex": REGEX,
            "save_url_template": "https://example.test/chat/{id}",
        },
        "output": output_cfg,
        "logging": {"file": "monitor.log", "level": "INFO"},
    }
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


def test_settings_from_config_reads_editable_values():
    config = load_config(REAL_CONFIG)
    values = settings_from_config(config)
    assert values == SettingsValues(
        toast=True,
        sound=False,
        auto_uia=True,
        clipboard_watch=True,
        hotkey="F9",
        keep_days=1,
    )


def test_write_settings_updates_values_and_preserves_comments(tmp_path):
    path = tmp_path / "config.yaml"
    original = REAL_CONFIG.read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")

    values = SettingsValues(
        toast=False,
        sound=True,
        auto_uia=False,
        clipboard_watch=False,
        hotkey="Ctrl+Alt+L",
        keep_days=3,
    )
    write_settings(path, values)

    text = path.read_text(encoding="utf-8")
    # Комментарии и остальные настройки не потеряны.
    assert "# Конфигурация «Приёмника ссылок»." in text
    assert "# T2 — глобальная горячая клавиша" in text
    assert "save_url_template" in text
    assert "auto_fallback" in text and 'auto_fallback: "notify"' in text
    assert 'hotkey: "Ctrl+Alt+L"' in text
    assert "  auto_uia: false" in text
    assert "  clipboard_watch: false" in text
    assert "  toast: false" in text
    assert "  sound: true" in text
    assert "  keep_days: 3" in text
    assert sum(1 for line in text.splitlines() if line.replace(" ", "").startswith("keep_days:")) == 1
    assert not (tmp_path / "config.yaml.tmp").exists()

    loaded = load_config(path)
    assert loaded.notifications.toast is False
    assert loaded.notifications.sound is True
    assert loaded.triggers.auto_uia is False
    assert loaded.triggers.clipboard_watch is False
    assert loaded.triggers.hotkey == "Ctrl+Alt+L"
    assert loaded.output.keep_days == 3
    # Неизменяемые поля остались прежними.
    assert loaded.triggers.auto_poll_ms == load_config(REAL_CONFIG).triggers.auto_poll_ms
    assert loaded.link.url_regex == load_config(REAL_CONFIG).link.url_regex
    assert loaded.output.line_format == "№{number} {timestamp}  {url}"
    assert loaded.output.timestamp_format == "%d.%m %H:%M:%S"
    assert loaded.triggers.allowed_browsers == ("browser.exe",)

    # Пустая горячая клавиша = выключить T2; записывается строкой "".
    write_settings(path, SettingsValues(toast=False, hotkey="", keep_days=2))
    text = path.read_text(encoding="utf-8")
    assert 'hotkey: ""' in text
    assert "  keep_days: 2" in text
    assert load_config(path).triggers.hotkey == ""
    assert load_config(path).notifications.toast is False
    assert load_config(path).output.keep_days == 2


def test_write_settings_adds_missing_sections(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "\n".join(
            [
                "# только обязательные разделы",
                "link:",
                f"  url_regex: '{REGEX}'",
                "  save_url_template: 'https://example.test/chat/{id}'",
                "output:",
                "  file: links.txt",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    write_settings(
        path,
        SettingsValues(
            toast=False,
            sound=True,
            auto_uia=False,
            clipboard_watch=False,
            hotkey="F10",
            keep_days=5,
        ),
    )

    text = path.read_text(encoding="utf-8")
    assert "# только обязательные разделы" in text
    assert "triggers:" in text and "notifications:" in text and "output:" in text
    loaded = load_config(path)
    assert loaded.notifications.toast is False
    assert loaded.notifications.sound is True
    assert loaded.triggers.auto_uia is False
    assert loaded.triggers.clipboard_watch is False
    assert loaded.triggers.hotkey == "F10"
    assert loaded.output.keep_days == 5


def test_write_settings_adds_missing_keys_to_existing_section(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "\n".join(
            [
                "triggers:",
                "  auto_uia: true",
                "  # комментарий про другие триггеры",
                "link:",
                f"  url_regex: '{REGEX}'",
                "output:",
                "  file: links.txt",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    write_settings(
        path,
        SettingsValues(toast=False, sound=False, auto_uia=False, clipboard_watch=False, hotkey=""),
    )

    loaded = load_config(path)
    assert loaded.triggers.auto_uia is False
    assert loaded.triggers.clipboard_watch is False
    assert loaded.triggers.hotkey == ""
    assert loaded.notifications.toast is False
    assert loaded.output.keep_days == 1
    text = path.read_text(encoding="utf-8")
    assert "# комментарий про другие триггеры" in text


def test_write_settings_raises_if_config_missing(tmp_path):
    with pytest.raises(ConfigError, match="Не удалось прочитать"):
        write_settings(tmp_path / "missing.yaml", SettingsValues())


def test_write_settings_rejects_invalid_keep_days(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(REAL_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    before = path.read_bytes()
    for bad in (0, -2, True):
        with pytest.raises(ConfigError, match="keep_days"):
            write_settings(path, SettingsValues(keep_days=bad))
    assert path.read_bytes() == before


def test_update_config_text_handles_crlf():
    text = "triggers:\r\n  hotkey: \"F9\"\r\nnotifications:\r\n  toast: true\r\n"
    result = update_config_text(text, SettingsValues(toast=False, hotkey="F8"))
    assert "\r\n" in result
    assert "  toast: false\r\n" in result
    assert '  hotkey: "F8"\r\n' in result
    parsed = yaml.safe_load(result)
    assert parsed["notifications"]["toast"] is False
    assert parsed["triggers"]["hotkey"] == "F8"
    assert parsed["output"]["keep_days"] == 1


def test_app_apply_settings_updates_notifications_and_saves_config(tmp_path):
    path = _write_minimal_config(tmp_path)
    app = App(load_config(path), use_tray=False)
    assert app.notifier._toast is True
    assert app.notifier._sound is False

    error = app._apply_settings(
        SettingsValues(
            toast=False,
            sound=True,
            auto_uia=False,
            clipboard_watch=False,
            hotkey="",
        )
    )
    assert error is None
    assert app.notifier._toast is False
    assert app.notifier._sound is True
    assert app.config.notifications.toast is False
    assert app.config.notifications.sound is True
    assert app.config.triggers.auto_uia is False
    assert app.config.triggers.clipboard_watch is False
    assert app.config.triggers.hotkey == ""
    assert app._triggers == []

    loaded = load_config(path)
    assert loaded.notifications.toast is False
    assert loaded.notifications.sound is True
    assert loaded.triggers.auto_uia is False
    assert loaded.triggers.clipboard_watch is False
    assert loaded.triggers.hotkey == ""

    # Можно включить уведомления обратно без перезапуска.
    assert app._apply_settings(
        SettingsValues(toast=True, sound=False, auto_uia=False, clipboard_watch=False, hotkey="")
    ) is None
    assert app.notifier._toast is True
    assert load_config(path).notifications.toast is True


def test_app_apply_settings_updates_keep_days_and_prunes_immediately(tmp_path):
    path = _write_minimal_config(
        tmp_path,
        output={
            "keep_days": 2,
        },
    )
    today = date.today()
    y1 = today - timedelta(days=1)
    y2 = today - timedelta(days=2)
    data = {
        "AB-1": (y2, "https://example.test/chat/1"),
        "AB-2": (y1, "https://example.test/chat/2"),
        "AB-3": (today, "https://example.test/chat/3"),
    }
    links = tmp_path / "links.txt"
    links.write_bytes(
        "".join(
            f"{day.strftime('%Y-%m-%d')} 10:00:00  {url}\r\n"
            for day, url in data.values()
        ).encode("utf-8")
    )
    app = App(load_config(path), use_tray=False)
    assert app.storage.keep_days == 2

    error = app._apply_settings(
        SettingsValues(
            toast=True,
            sound=False,
            auto_uia=False,
            clipboard_watch=False,
            hotkey="",
            keep_days=1,
        )
    )
    assert error is None
    assert app.storage.keep_days == 1
    assert app.config.output.keep_days == 1
    assert load_config(path).output.keep_days == 1
    remaining = links.read_bytes().decode("utf-8").splitlines()
    assert remaining == [f"{today.strftime('%Y-%m-%d')} 10:00:00  https://example.test/chat/3"]
    assert app.storage.next_number == 2


def test_app_apply_settings_plays_sound_confirmation_only_when_enabling(tmp_path):
    path = _write_minimal_config(tmp_path)
    app = App(load_config(path), use_tray=False)
    played: list[int] = []
    app.notifier.play_sound = lambda: played.append(1)  # type: ignore[method-assign]

    def values(sound: bool, keep_days: int = 1) -> SettingsValues:
        return SettingsValues(
            toast=True,
            sound=sound,
            auto_uia=False,
            clipboard_watch=False,
            hotkey="",
            keep_days=keep_days,
        )

    assert app._apply_settings(values(True)) is None
    assert played == [1]  # включили звук — сразу короткий сигнал для проверки

    assert app._apply_settings(values(True)) is None
    assert played == [1]  # звук уже включён — повторно не сигналим

    assert app._apply_settings(values(False)) is None
    assert played == [1]

    assert app._apply_settings(values(True)) is None
    assert played == [1, 1]


def test_app_apply_settings_rejects_invalid_keep_days(tmp_path):
    path = _write_minimal_config(tmp_path)
    before = path.read_bytes()
    app = App(load_config(path), use_tray=False)
    for bad in (0, -1):
        error = app._apply_settings(
            SettingsValues(
                toast=True,
                sound=False,
                auto_uia=False,
                clipboard_watch=False,
                hotkey="",
                keep_days=bad,
            )
        )
        assert error is not None and "срок хранения" in error.lower()
    assert path.read_bytes() == before
    assert app.storage.keep_days == 1


def test_app_apply_settings_rejects_invalid_hotkey(tmp_path):
    path = _write_minimal_config(tmp_path)
    before = path.read_bytes()
    app = App(load_config(path), use_tray=False)

    error = app._apply_settings(
        SettingsValues(
            toast=False,
            sound=True,
            auto_uia=False,
            clipboard_watch=False,
            hotkey="НеКлавиша",
        )
    )
    assert error is not None and "горячая клавиша" in error.lower()
    assert path.read_bytes() == before
    assert app.config.notifications.toast is True
    assert app.notifier._toast is True
