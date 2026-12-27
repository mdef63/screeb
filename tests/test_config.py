import sys
from pathlib import Path

import pytest
import yaml

from app.config import ConfigError, default_config_path, load_config

ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = ROOT / "config.yaml"


def _minimal_config(tmp_path: Path, **overrides) -> Path:
    data = {
        "triggers": {"auto_uia": False, "hotkey": "", "clipboard_watch": False},
        "link": {
            "url_regex": r"^https://example\.test/chat/(?P<id>\d+)$",
            "save_url_template": "https://example.test/chat/{id}",
        },
        "output": {
            "file": "links.txt",
            "line_format": "{timestamp}  {url}",
            "timestamp_format": "%Y-%m-%d %H:%M:%S",
        },
    }
    data.update(overrides)
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


def test_line_format_rejects_url_before_timestamp(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "{url}  {timestamp}",
            "timestamp_format": "%Y-%m-%d %H:%M:%S",
        },
    )
    with pytest.raises(ConfigError, match="до \\{timestamp\\}"):
        load_config(path)


def test_line_format_requires_timestamp(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "№{number}  {url}",
            "timestamp_format": "%Y-%m-%d %H:%M:%S",
        },
    )
    with pytest.raises(ConfigError, match="содержать \\{timestamp\\}"):
        load_config(path)


def test_line_format_rejects_multiple_timestamps(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "№{number} {timestamp}  {timestamp}  {url}",
            "timestamp_format": "%d.%m %H:%M:%S",
        },
    )
    with pytest.raises(ConfigError, match="ровно один раз"):
        load_config(path)


def test_real_config_is_valid():
    config = load_config(REAL_CONFIG)
    assert config.output.line_format == "№{number} {timestamp}  {url}"
    assert config.output.timestamp_format == "%d.%m %H:%M:%S"
    assert config.output.keep_days == 1
    # В настройках оставлен только Яндекс Браузер.
    assert config.triggers.allowed_browsers == ("browser.exe",)


def test_defaults_keep_days_and_only_yandex_browser(tmp_path):
    path = _minimal_config(tmp_path)
    config = load_config(path)
    assert config.output.keep_days == 1
    assert config.triggers.allowed_browsers == ("browser.exe",)


def test_output_keep_days_can_be_changed(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "№{number} {timestamp}  {url}",
            "timestamp_format": "%d.%m %H:%M:%S",
            "keep_days": 3,
        },
    )
    assert load_config(path).output.keep_days == 3


@pytest.mark.parametrize("bad", [0, -1, "2", True, 1.5, None])
def test_output_keep_days_rejects_invalid_values(tmp_path, bad):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "№{number} {timestamp}  {url}",
            "timestamp_format": "%d.%m %H:%M:%S",
            "keep_days": bad,
        },
    )
    with pytest.raises(ConfigError, match="keep_days"):
        load_config(path)


def test_only_yandex_browser_in_all_shipped_configs():
    for path in (REAL_CONFIG, ROOT / "dist" / "config.yaml", ROOT / "test_crm" / "config.yaml"):
        assert load_config(path).triggers.allowed_browsers == ("browser.exe",), path


def test_yearless_timestamp_format_is_accepted(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "№{number} {timestamp}  {url}",
            "timestamp_format": "%d.%m %H:%M:%S",
        },
    )
    config = load_config(path)
    assert config.output.line_format == "№{number} {timestamp}  {url}"
    assert config.output.timestamp_format == "%d.%m %H:%M:%S"


def test_timestamp_format_without_day_is_rejected(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "№{number} {timestamp}  {url}",
            "timestamp_format": "%m.%Y %H:%M:%S",
        },
    )
    with pytest.raises(ConfigError, match="день и месяц"):
        load_config(path)


def test_timestamp_format_without_date_is_rejected(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "{timestamp}  {url}",
            "timestamp_format": "не дата",
        },
    )
    with pytest.raises(ConfigError, match="timestamp_format"):
        load_config(path)


def test_custom_timestamp_format_is_accepted(tmp_path):
    path = _minimal_config(
        tmp_path,
        output={
            "file": "links.txt",
            "line_format": "{timestamp}  {url}",
            "timestamp_format": "%d.%m.%Y %H:%M:%S",
        },
    )
    config = load_config(path)
    assert config.output.timestamp_format == "%d.%m.%Y %H:%M:%S"


def test_frozen_default_config_is_created_next_to_exe(tmp_path, monkeypatch):
    exe_dir = tmp_path / "app"
    exe_dir.mkdir()
    meipass = tmp_path / "_MEI123"
    meipass.mkdir()
    (meipass / "config.yaml").write_text(
        REAL_CONFIG.read_text(encoding="utf-8"), encoding="utf-8"
    )
    exe = exe_dir / "Приёмник ссылок.exe"

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

    assert default_config_path() == exe_dir / "config.yaml"
    config = load_config()

    created = exe_dir / "config.yaml"
    assert created.is_file()
    assert not (exe_dir / "config.yaml.tmp").exists()
    assert config.config_path == created.resolve()
    assert config.base_dir == exe_dir.resolve()
    assert config.output_file == (exe_dir / "links.txt").resolve()
    assert config.seen_file == exe_dir.resolve() / "data" / "seen.json"


def test_frozen_existing_config_is_not_overwritten(tmp_path, monkeypatch):
    exe_dir = tmp_path / "app"
    exe_dir.mkdir()
    meipass = tmp_path / "_MEI123"
    meipass.mkdir()
    (meipass / "config.yaml").write_text(
        REAL_CONFIG.read_text(encoding="utf-8"), encoding="utf-8"
    )
    custom = _minimal_config(exe_dir)
    original = custom.read_text(encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "Приёмник ссылок.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

    config = load_config()
    assert config.link.url_regex == r"^https://example\.test/chat/(?P<id>\d+)$"
    assert custom.read_text(encoding="utf-8") == original


def test_non_frozen_default_config_is_project_config():
    assert default_config_path() == REAL_CONFIG
