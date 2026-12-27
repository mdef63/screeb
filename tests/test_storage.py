import json
import re
from datetime import datetime

from app.processor import (
    STATUS_INVALID,
    STATUS_NOT_URL,
    STATUS_SAVED,
    Processor,
)
from app.storage import LinkStorage

REGEX = re.compile(
    r"^https://crm\.company\.local/tickets/(?P<id>[A-Za-z]+-\d+)(?:[/?#].*)?$"
)
URL = "https://crm.company.local/tickets/AB-12345"
WHEN = datetime(2026, 12, 24, 14, 35, 7)


def make_storage(tmp_path, line_format="{timestamp}  {url}"):
    return LinkStorage(
        output_file=tmp_path / "links.txt",
        seen_file=tmp_path / "data" / "seen.json",
        url_re=REGEX,
        line_format=line_format,
        timestamp_format="%Y-%m-%d %H:%M:%S",
    )


def test_add_new_writes_exact_line_with_crlf(tmp_path):
    storage = make_storage(tmp_path)
    line = storage.add_new("AB-12345", URL, when=WHEN)
    assert line == f"2026-12-24 14:35:07  {URL}"
    raw = (tmp_path / "links.txt").read_bytes()
    assert raw == (line + "\r\n").encode("utf-8")
    assert storage.is_seen("ab-12345")  # без учёта регистра
    seen = json.loads((tmp_path / "data" / "seen.json").read_text(encoding="utf-8"))
    assert seen["seen"] == ["AB-12345"]
    assert not (tmp_path / "data" / "seen.json.tmp").exists()


def test_ensure_output_file_creates_empty_file_and_keeps_existing(tmp_path):
    storage = make_storage(tmp_path)
    links = tmp_path / "links.txt"
    assert not links.exists()

    storage.ensure_output_file()
    assert links.is_file()
    assert links.read_bytes() == b""

    line = storage.add_new("AB-12345", URL, when=WHEN)
    assert line is not None
    content = links.read_bytes()
    storage.ensure_output_file()
    assert links.read_bytes() == content


def test_repeated_id_is_saved_again(tmp_path):
    # Обращение может вернуться — тот же ID сохраняется снова.
    storage = make_storage(tmp_path)
    assert storage.add_new("AB-12345", URL, when=WHEN) is not None
    assert storage.add_new("AB-12345", URL, when=WHEN) is not None
    assert storage.add_new("ab-12345", URL, when=WHEN) is not None
    assert (tmp_path / "links.txt").read_text(encoding="utf-8").count(URL) == 3
    seen = json.loads((tmp_path / "data" / "seen.json").read_text(encoding="utf-8"))
    assert seen["seen"] == ["AB-12345"]  # ID в списке встречавшихся один раз


def test_restart_recovers_ids_from_links_when_state_missing(tmp_path):
    storage = make_storage(tmp_path)
    storage.add_new("AB-12345", URL, when=WHEN)
    (tmp_path / "data" / "seen.json").unlink()

    restarted = make_storage(tmp_path)
    assert restarted.is_seen("AB-12345")
    # Вернувшееся обращение снова записывается, даже если ID уже был.
    assert restarted.add_new("AB-12345", URL, when=WHEN) is not None
    assert (tmp_path / "links.txt").read_text(encoding="utf-8").count(URL) == 2


def test_corrupt_seen_json_does_not_break_startup(tmp_path):
    storage = make_storage(tmp_path)
    storage.add_new("AB-12345", URL, when=WHEN)
    (tmp_path / "data" / "seen.json").write_text("{не json", encoding="utf-8")

    restarted = make_storage(tmp_path)
    assert restarted.is_seen("AB-12345")


def test_processor_saves_new_link(tmp_path):
    storage = make_storage(tmp_path)
    processor = Processor(storage, REGEX)

    result = processor.process_text("  crm.company.local/tickets/AB-12345  ")
    assert result.status == STATUS_SAVED
    assert result.ticket_id == "AB-12345"
    assert result.message == "Сохранено: AB-12345"
    assert (tmp_path / "links.txt").read_text(encoding="utf-8").strip().endswith(URL)

    again = processor.process_text(URL)
    assert again.status == STATUS_SAVED
    assert again.message == "Сохранено: AB-12345"
    assert (tmp_path / "links.txt").read_text(encoding="utf-8").count(URL) == 2


def test_processor_statuses(tmp_path):
    storage = make_storage(tmp_path)
    processor = Processor(storage, REGEX)

    invalid = processor.process_text("https://example.com/tickets/AB-12345")
    assert invalid.status == STATUS_INVALID
    assert invalid.message == "Это не ссылка на обращение"

    not_url = processor.process_text("просто какой-то текст")
    assert not_url.status == STATUS_NOT_URL
    assert not_url.url is None


def test_preview_does_not_modify_files(tmp_path):
    storage = make_storage(tmp_path)
    processor = Processor(storage, REGEX)

    result = processor.preview_text("crm.company.local/tickets/AB-12345", when=WHEN)
    assert result.status == STATUS_SAVED
    assert result.line == f"2026-12-24 14:35:07  {URL}"
    assert not (tmp_path / "links.txt").exists()
    assert not (tmp_path / "data" / "seen.json").exists()

    processor.process_text(URL)
    again = processor.preview_text(URL, when=WHEN)
    assert again.status == STATUS_SAVED
    assert again.line == f"2026-12-24 14:35:07  {URL}"
