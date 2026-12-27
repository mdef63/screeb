import re
from datetime import date, datetime, timedelta

import yaml

from app.config import load_config
from app.main import App
from app.processor import STATUS_SAVED, Processor
from app.storage import LinkStorage

REGEX = re.compile(
    r"^https://crm\.company\.local/tickets/(?P<id>[A-Za-z]+-\d+)(?:[/?#].*)?$"
)
DAY1 = datetime(2026, 12, 21, 10, 0, 0)
DAY2 = datetime(2026, 12, 22, 9, 0, 0)


def url(ticket_id: str) -> str:
    return f"https://crm.company.local/tickets/{ticket_id}"


def make_storage(tmp_path) -> LinkStorage:
    return LinkStorage(
        output_file=tmp_path / "links.txt",
        seen_file=tmp_path / "data" / "seen.json",
        url_re=REGEX,
        line_format="{timestamp}  {url}",
        timestamp_format="%Y-%m-%d %H:%M:%S",
    )


def read_raw(path) -> str:
    return path.read_bytes().decode("utf-8")


def test_new_day_removes_previous_day_records(tmp_path):
    storage = make_storage(tmp_path)
    line1 = storage.add_new("AB-1", url("AB-1"), when=DAY1)
    line2 = storage.add_new("AB-2", url("AB-2"), when=DAY1)
    assert line1 is not None and line2 is not None

    line3 = storage.add_new("AB-3", url("AB-3"), when=DAY2)
    assert line3 is not None

    assert read_raw(tmp_path / "links.txt") == line3 + "\r\n"
    seen_text = (tmp_path / "data" / "seen.json").read_text(encoding="utf-8")
    # ID удалённых записей остаются в списке встречавшихся ID.
    assert '"AB-1"' in seen_text and '"AB-2"' in seen_text and '"AB-3"' in seen_text


def test_records_of_same_day_are_kept(tmp_path):
    storage = make_storage(tmp_path)
    line1 = storage.add_new("AB-1", url("AB-1"), when=DAY1)
    line2 = storage.add_new("AB-2", url("AB-2"), when=DAY1)
    assert read_raw(tmp_path / "links.txt") == f"{line1}\r\n{line2}\r\n"


def test_prune_old_removes_other_dates_and_keeps_today(tmp_path):
    links = tmp_path / "links.txt"
    links.write_bytes(
        (
            "2026-12-21 10:00:00  " + url("AB-1") + "\r\n"
            "\r\n"
            "2026-12-22 09:00:00  " + url("AB-2") + "\r\n"
            "2026-12-21 23:59:59  " + url("AB-3") + "\r\n"
            "заметка без даты\r\n"
            "2026-12-22 12:30:00  " + url("AB-4") + "\r\n"
        ).encode("utf-8")
    )
    storage = make_storage(tmp_path)

    removed = storage.prune_old(date(2026, 12, 22))
    assert removed == 2
    assert read_raw(links) == (
        "2026-12-22 09:00:00  " + url("AB-2") + "\r\n"
        "заметка без даты\r\n"
        "2026-12-22 12:30:00  " + url("AB-4") + "\r\n"
    )
    assert storage.prune_old(date(2026, 12, 22)) == 0  # повторно — нечего удалять


def test_prune_old_without_file_is_noop(tmp_path):
    storage = make_storage(tmp_path)
    assert storage.prune_old(date(2026, 12, 22)) == 0
    assert not (tmp_path / "links.txt").exists()


def test_prune_old_empties_file_if_no_today_records(tmp_path):
    links = tmp_path / "links.txt"
    links.write_bytes(
        ("2026-12-21 10:00:00  " + url("AB-1") + "\r\n").encode("utf-8")
    )
    storage = make_storage(tmp_path)

    assert storage.prune_old(date(2026, 12, 22)) == 1
    assert links.exists()
    assert links.read_bytes() == b""


def test_same_id_is_saved_again_after_daily_cleanup(tmp_path):
    storage = make_storage(tmp_path)
    storage.add_new("AB-1", url("AB-1"), when=DAY1)

    # На следующий день вчерашняя строка удалена, а вернувшийся ID
    # сохраняется заново.
    line = storage.add_new("AB-1", url("AB-1"), when=DAY2)
    assert line == f"2026-12-22 09:00:00  {url('AB-1')}"
    assert storage.is_seen("AB-1")
    assert read_raw(tmp_path / "links.txt") == line + "\r\n"


def test_app_startup_removes_yesterday_records(tmp_path):
    today = datetime.now().date()
    yesterday = today - timedelta(days=1)
    old_line = f"{yesterday:%Y-%m-%d} 10:00:00  {url('AB-1')}"
    today_line = f"{today:%Y-%m-%d} 09:00:00  {url('AB-2')}"
    links = tmp_path / "links.txt"
    links.write_bytes((old_line + "\r\n" + today_line + "\r\n").encode("utf-8"))

    config_path = tmp_path / "config.yaml"
    data = {
        "triggers": {"auto_uia": False, "hotkey": "", "clipboard_watch": False},
        "link": {
            "url_regex": REGEX.pattern,
            "save_url_template": "https://crm.company.local/chat/{id}",
        },
        "output": {
            "file": "links.txt",
            "line_format": "{timestamp}  {url}",
            "timestamp_format": "%Y-%m-%d %H:%M:%S",
        },
        "logging": {"file": "monitor.log", "level": "INFO"},
    }
    config_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    app = App(load_config(config_path), use_tray=False)
    assert app.run(duration=0.1) == 0
    assert read_raw(links) == today_line + "\r\n"


def test_app_startup_creates_empty_links_file(tmp_path):
    config_path = tmp_path / "config.yaml"
    data = {
        "triggers": {"auto_uia": False, "hotkey": "", "clipboard_watch": False},
        "link": {"url_regex": REGEX.pattern},
        "output": {
            "file": "links.txt",
            "line_format": "{timestamp}  {url}",
            "timestamp_format": "%Y-%m-%d %H:%M:%S",
        },
        "logging": {"file": "monitor.log", "level": "INFO"},
    }
    config_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    links = tmp_path / "links.txt"
    assert not links.exists()

    app = App(load_config(config_path), use_tray=False)
    assert app.run(duration=0.1) == 0

    assert links.is_file()
    assert links.read_bytes() == b""


def test_processor_new_day_removes_old_line_and_saves_new(tmp_path):
    storage = make_storage(tmp_path)
    processor = Processor(storage, REGEX)
    first = processor.process_text(url("AB-1"))
    assert first.status == STATUS_SAVED
    # Подменяем дату в уже записанной строке на «вчерашнюю».
    links = tmp_path / "links.txt"
    raw = read_raw(links)
    (tmp_path / "links.txt").write_bytes(
        raw.replace(datetime.now().strftime("%Y-%m-%d"), "2020-01-01", 1).encode(
            "utf-8"
        )
    )

    second = processor.process_text(url("AB-2"))
    assert second.status == STATUS_SAVED
    content = read_raw(links)
    assert "2020-01-01" not in content
    assert content.count("AB-1") == 0
    assert content.strip().endswith(url("AB-2"))

    # Повторный AB-2 и вернувшийся AB-1 сохраняются снова (без дедупликации).
    third = processor.process_text(url("AB-2"))
    assert third.status == STATUS_SAVED
    assert read_raw(links).count(url("AB-2")) == 2
    fourth = processor.process_text(url("AB-1"))
    assert fourth.status == STATUS_SAVED
    assert read_raw(links).count(url("AB-1")) == 1
