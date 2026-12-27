import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from app.config import ConfigError, load_config
from app.links import extract_ticket, normalize_url
from app.processor import (
    STATUS_INVALID,
    STATUS_SAVED,
    Processor,
)
from app.storage import LinkStorage

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.yaml"

REGEX = re.compile(
    r"^https?://supchat\.taxi\.yandex-team\.ru/(?:chat|main/online)/"
    r"(?P<id>[0-9a-fA-F]{24})(?:[/?#].*)?$"
)
ID = "6b2d9acbba95aec6caf4e022"
DISPLAYED_URL = f"https://supchat.taxi.yandex-team.ru/main/online/{ID}"
CHAT_URL = f"https://supchat.taxi.yandex-team.ru/chat/{ID}"
TEMPLATE = "https://supchat.taxi.yandex-team.ru/chat/{id}"
WHEN = datetime(2026, 12, 25, 12, 0, 0)


def test_real_config_matches_both_url_forms():
    config = load_config(CONFIG)
    assert config.link.save_url_template == TEMPLATE

    displayed = extract_ticket(DISPLAYED_URL, config.url_re)
    chat = extract_ticket(CHAT_URL, config.url_re)
    assert displayed is not None and displayed.id == ID
    assert chat is not None and chat.id == ID


@pytest.mark.parametrize(
    "url",
    [
        DISPLAYED_URL,
        CHAT_URL,
        DISPLAYED_URL + "/",
        DISPLAYED_URL + "?tab=info",
        DISPLAYED_URL + "#top",
        CHAT_URL + "/",
    ],
)
def test_extract_ticket_accepts_chat_and_displayed_urls(url):
    link = extract_ticket(url, REGEX)
    assert link is not None
    assert link.id == ID


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://supchat.taxi.yandex-team.ru/main/online/",
        "https://supchat.taxi.yandex-team.ru/main/online/6b2d9acbba95aec6caf4e02",  # 23
        "https://supchat.taxi.yandex-team.ru/main/online/6b2d9acbba95aec6caf4e0220",  # 25
        "https://supchat.taxi.yandex-team.ru/main/online/6b2d9acbba95aec6caf4e02z",
        "https://supchat.taxi.yandex-team.ru/other/" + ID,
        "https://supchat.taxi.yandex-team.ru.evil.example/main/online/" + ID,
        "https://example.com/main/online/" + ID,
        "https://supchat.taxi.yandex-team.ru/chat/AB-12345",
    ],
)
def test_extract_ticket_rejects_foreign_links(url):
    assert extract_ticket(url, REGEX) is None


def test_normalize_displayed_url_without_scheme():
    assert (
        normalize_url(f"supchat.taxi.yandex-team.ru/main/online/{ID}")
        == DISPLAYED_URL
    )


def make_processor(tmp_path, template=TEMPLATE):
    storage = LinkStorage(
        output_file=tmp_path / "links.txt",
        seen_file=tmp_path / "data" / "seen.json",
        url_re=REGEX,
        line_format="{timestamp}  {url}",
        timestamp_format="%Y-%m-%d %H:%M:%S",
    )
    return storage, Processor(storage, REGEX, template)


def test_displayed_url_is_saved_as_chat_url(tmp_path):
    storage, processor = make_processor(tmp_path)

    result = processor.process_text(DISPLAYED_URL)
    assert result.status == STATUS_SAVED
    assert result.ticket_id == ID
    assert result.url == CHAT_URL
    assert result.line is not None and result.line.endswith("  " + CHAT_URL)
    content = (tmp_path / "links.txt").read_bytes().decode("utf-8")
    assert content.endswith(f"  {CHAT_URL}\r\n")
    assert "/main/online/" not in content

    # Обращение может вернуться: та же ссылка (уже в виде /chat/<id>)
    # сохраняется ещё раз.
    again = processor.process_text(CHAT_URL)
    assert again.status == STATUS_SAVED
    assert again.ticket_id == ID
    assert again.url == CHAT_URL
    content = (tmp_path / "links.txt").read_bytes().decode("utf-8")
    assert content.count(CHAT_URL) == 2


def test_preview_shows_chat_url_without_writing(tmp_path):
    storage, processor = make_processor(tmp_path)

    result = processor.preview_text(DISPLAYED_URL, when=WHEN)
    assert result.status == STATUS_SAVED
    assert result.url == CHAT_URL
    assert result.line == f"2026-12-25 12:00:00  {CHAT_URL}"
    assert not (tmp_path / "links.txt").exists()
    assert not (tmp_path / "data" / "seen.json").exists()


def test_chat_url_from_file_is_recovered_for_dedup(tmp_path):
    storage, processor = make_processor(tmp_path)
    processor.process_text(DISPLAYED_URL)
    (tmp_path / "data" / "seen.json").unlink()

    restarted = LinkStorage(
        output_file=tmp_path / "links.txt",
        seen_file=tmp_path / "data" / "seen.json",
        url_re=REGEX,
    )
    assert restarted.is_seen(ID)
    # ID восстановлен из links.txt; повторное сохранение того же ID разрешено.
    line = restarted.add_new(ID, CHAT_URL)
    assert line is not None
    assert line.endswith("  " + CHAT_URL)
    assert (tmp_path / "links.txt").read_bytes().decode("utf-8").count(CHAT_URL) == 2


def test_non_matching_link_is_invalid(tmp_path):
    storage, processor = make_processor(tmp_path)
    result = processor.process_text("https://supchat.taxi.yandex-team.ru/main/online/")
    assert result.status == STATUS_INVALID
    assert not (tmp_path / "links.txt").exists()


def test_default_template_keeps_source_url(tmp_path):
    storage, processor = make_processor(tmp_path, template="{url}")
    result = processor.process_text(DISPLAYED_URL)
    assert result.status == STATUS_SAVED
    assert result.url == DISPLAYED_URL


def _write_config(tmp_path, link: dict) -> Path:
    path = tmp_path / "config.yaml"
    data = {
        "triggers": {},
        "link": {"url_regex": REGEX.pattern, **link},
        "output": {"file": "links.txt"},
    }
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


def test_config_rejects_template_without_placeholder(tmp_path):
    path = _write_config(
        tmp_path,
        {"save_url_template": "https://supchat.taxi.yandex-team.ru/chat/fixed"},
    )
    with pytest.raises(ConfigError, match="save_url_template"):
        load_config(path)


def test_config_rejects_unknown_placeholder(tmp_path):
    path = _write_config(
        tmp_path,
        {"save_url_template": "https://supchat.taxi.yandex-team.ru/chat/{ticket}"},
    )
    with pytest.raises(ConfigError, match="save_url_template"):
        load_config(path)


def test_config_defaults_save_template_to_source_url(tmp_path):
    path = _write_config(tmp_path, {})
    config = load_config(path)
    assert config.link.save_url_template == "{url}"
