import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from app.config import load_config
from app.processor import STATUS_SAVED, Processor
from app.storage import LinkStorage

ROOT = Path(__file__).resolve().parent.parent
REGEX = re.compile(
    r"^https://crm\.company\.local/tickets/(?P<id>[A-Za-z]+-\d+)(?:[/?#].*)?$"
)
LINE_FORMAT = "№{number} {timestamp}  {url}"
TIMESTAMP_FORMAT = "%d.%m %H:%M:%S"
TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


def url(ticket_id: str) -> str:
    return f"https://crm.company.local/tickets/{ticket_id}"


def dt(day: date, hour: int = 9, minute: int = 0, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, second)


def stamp(when: datetime) -> str:
    return when.strftime(TIMESTAMP_FORMAT)


def expected(number: int, when: datetime, ticket_id: str) -> str:
    return f"№{number} {stamp(when)}  {url(ticket_id)}"


def make_storage(
    tmp_path,
    line_format: str = LINE_FORMAT,
    timestamp_format: str = TIMESTAMP_FORMAT,
    keep_days: int = 1,
) -> LinkStorage:
    return LinkStorage(
        output_file=tmp_path / "links.txt",
        seen_file=tmp_path / "data" / "seen.json",
        url_re=REGEX,
        line_format=line_format,
        timestamp_format=timestamp_format,
        keep_days=keep_days,
    )


def lines_of(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_bytes().decode("utf-8").splitlines()


def test_fresh_file_numbers_records_in_order(tmp_path):
    storage = make_storage(tmp_path)
    assert storage.next_number == 1

    when1, when2, when3 = dt(TODAY, 9, 0, 0), dt(TODAY, 9, 5, 0), dt(TODAY, 9, 10, 0)
    line1 = storage.add_new("AB-1", url("AB-1"), when=when1)
    line2 = storage.add_new("AB-2", url("AB-2"), when=when2)
    line3 = storage.add_new("AB-3", url("AB-3"), when=when3)

    assert line1 == expected(1, when1, "AB-1")
    assert line2 == expected(2, when2, "AB-2")
    assert line3 == expected(3, when3, "AB-3")
    # Точный формат из задачи: «№1 26.12 09:00:00  https://…».
    assert re.match(r"^№1 \d{2}\.\d{2} \d{2}:\d{2}:\d{2}  https://", line1)
    assert lines_of(tmp_path / "links.txt") == [line1, line2, line3]
    raw = (tmp_path / "links.txt").read_bytes()
    assert raw == (line1 + "\r\n" + line2 + "\r\n" + line3 + "\r\n").encode("utf-8")
    assert storage.next_number == 4


def test_repeated_id_gets_next_number(tmp_path):
    # Обращение может вернуться — тот же ID сохраняется с новым номером.
    storage = make_storage(tmp_path)
    when1, when2, when3 = dt(TODAY, 9, 0, 0), dt(TODAY, 9, 1, 0), dt(TODAY, 9, 2, 0)
    line1 = storage.add_new("AB-1", url("AB-1"), when=when1)
    line2 = storage.add_new("AB-1", url("AB-1"), when=when2)
    line3 = storage.add_new("AB-2", url("AB-2"), when=when3)
    assert line1 == expected(1, when1, "AB-1")
    assert line2 == expected(2, when2, "AB-1")
    assert line3 == expected(3, when3, "AB-2")
    assert lines_of(tmp_path / "links.txt") == [line1, line2, line3]
    assert storage.is_seen("AB-1")
    assert storage.next_number == 4


def test_restart_continues_numbering(tmp_path):
    storage = make_storage(tmp_path)
    storage.add_new("AB-1", url("AB-1"), when=dt(TODAY, 9, 0, 0))
    storage.add_new("AB-2", url("AB-2"), when=dt(TODAY, 9, 5, 0))

    restarted = make_storage(tmp_path)
    assert restarted.next_number == 3
    assert restarted.is_seen("AB-1") and restarted.is_seen("AB-2")
    when3 = dt(TODAY, 9, 10, 0)
    line3 = restarted.add_new("AB-3", url("AB-3"), when=when3)
    assert line3 == expected(3, when3, "AB-3")
    assert lines_of(tmp_path / "links.txt") == [
        expected(1, dt(TODAY, 9, 0, 0), "AB-1"),
        expected(2, dt(TODAY, 9, 5, 0), "AB-2"),
        expected(3, when3, "AB-3"),
    ]


def test_preview_shows_next_number_without_changing_files(tmp_path):
    storage = make_storage(tmp_path)
    processor = Processor(storage, REGEX)
    links = tmp_path / "links.txt"

    preview = processor.preview_text(url("AB-1"), when=dt(TODAY, 9, 0, 0))
    assert preview.status == STATUS_SAVED
    assert preview.line == expected(1, dt(TODAY, 9, 0, 0), "AB-1")
    assert not links.exists()
    assert storage.next_number == 1

    saved = processor.process_text(url("AB-1"))
    assert saved.status == STATUS_SAVED
    assert saved.line is not None
    assert saved.line.startswith("№1 ")
    assert saved.line.endswith(f"  {url('AB-1')}")
    before = links.read_bytes()

    preview2 = processor.preview_text(url("AB-2"), when=dt(TODAY, 9, 5, 0))
    assert preview2.line == expected(2, dt(TODAY, 9, 5, 0), "AB-2")
    assert links.read_bytes() == before
    assert storage.next_number == 2

    # Повторный/вернувшийся ID тоже будет сохранён — со следующим номером.
    again = processor.preview_text(url("AB-1"), when=dt(TODAY, 9, 6, 0))
    assert again.status == STATUS_SAVED
    assert again.line == expected(2, dt(TODAY, 9, 6, 0), "AB-1")
    assert links.read_bytes() == before
    assert storage.next_number == 2


def test_new_day_cleanup_resets_numbering_to_one(tmp_path):
    storage = make_storage(tmp_path)
    storage.add_new("AB-1", url("AB-1"), when=dt(YESTERDAY, 10, 0, 0))
    storage.add_new("AB-2", url("AB-2"), when=dt(YESTERDAY, 10, 5, 0))
    assert storage.next_number == 3

    when = dt(TODAY, 9, 0, 0)
    line = storage.add_new("AB-3", url("AB-3"), when=when)
    assert line == expected(1, when, "AB-3")
    assert lines_of(tmp_path / "links.txt") == [line]
    assert storage.next_number == 2


def test_cleanup_renumbers_remaining_today_records(tmp_path):
    links = tmp_path / "links.txt"
    y_stamp = stamp(dt(YESTERDAY, 10, 0, 0))
    t_stamp1 = stamp(dt(TODAY, 9, 0, 0))
    t_stamp2 = stamp(dt(TODAY, 9, 5, 0))
    links.write_bytes(
        (
            f"№1 {y_stamp}  {url('AB-1')}\r\n"
            f"№2 {t_stamp1}  {url('AB-2')}\r\n"
            f"№3 {t_stamp2}  {url('AB-3')}\r\n"
            "заметка без даты\r\n"
        ).encode("utf-8")
    )
    storage = make_storage(tmp_path)

    removed = storage.prune_old(TODAY)
    assert removed == 1
    assert lines_of(links) == [
        f"№1 {t_stamp1}  {url('AB-2')}",
        f"№2 {t_stamp2}  {url('AB-3')}",
        "заметка без даты",
    ]
    assert storage.next_number == 3

    when = dt(TODAY, 9, 10, 0)
    line = storage.add_new("AB-4", url("AB-4"), when=when)
    assert line == expected(3, when, "AB-4")


def test_legacy_v39_numbered_lines_are_converted_to_new_format(tmp_path):
    """Строки прошлой версии «YYYY-MM-DD HH:MM:SS  №N  URL» переводятся в новый вид."""
    full1 = dt(TODAY, 9, 0, 0).strftime("%Y-%m-%d %H:%M:%S")
    full2 = dt(TODAY, 9, 5, 0).strftime("%Y-%m-%d %H:%M:%S")
    links = tmp_path / "links.txt"
    links.write_bytes(
        (
            f"{full1}  №1  {url('AB-1')}\r\n"
            "заметка без даты\r\n"
            f"{full2}  №2  {url('AB-2')}\r\n"
        ).encode("utf-8")
    )

    storage = make_storage(tmp_path)
    assert lines_of(links) == [
        expected(1, dt(TODAY, 9, 0, 0), "AB-1"),
        "заметка без даты",
        expected(2, dt(TODAY, 9, 5, 0), "AB-2"),
    ]
    assert storage.next_number == 3
    when = dt(TODAY, 9, 10, 0)
    assert storage.add_new("AB-3", url("AB-3"), when=when) == expected(3, when, "AB-3")


def test_legacy_v38_unnumbered_lines_are_converted_and_numbered(tmp_path):
    full1 = dt(TODAY, 9, 0, 0).strftime("%Y-%m-%d %H:%M:%S")
    full2 = dt(TODAY, 9, 5, 0).strftime("%Y-%m-%d %H:%M:%S")
    links = tmp_path / "links.txt"
    links.write_bytes(
        (
            f"{full1}  {url('AB-1')}\r\n"
            f"{full2}  {url('AB-2')}\r\n"
        ).encode("utf-8")
    )
    storage = make_storage(tmp_path)
    assert lines_of(links) == [
        expected(1, dt(TODAY, 9, 0, 0), "AB-1"),
        expected(2, dt(TODAY, 9, 5, 0), "AB-2"),
    ]
    assert storage.next_number == 3
    assert storage.is_seen("AB-1") and storage.is_seen("AB-2")


def test_legacy_lines_are_cleaned_by_date_and_renumbered(tmp_path):
    full_y = dt(YESTERDAY, 10, 0, 0).strftime("%Y-%m-%d %H:%M:%S")
    full_t = dt(TODAY, 9, 0, 0).strftime("%Y-%m-%d %H:%M:%S")
    links = tmp_path / "links.txt"
    links.write_bytes(
        (
            f"{full_y}  №1  {url('AB-1')}\r\n"
            f"{full_t}  №2  {url('AB-2')}\r\n"
        ).encode("utf-8")
    )
    storage = make_storage(tmp_path)
    removed = storage.prune_old(TODAY)
    assert removed == 1
    assert lines_of(links) == [expected(1, dt(TODAY, 9, 0, 0), "AB-2")]


def test_year_boundary_cleanup_with_yearless_dates(tmp_path):
    links = tmp_path / "links.txt"
    links.write_bytes(
        (
            f"№1 31.12 23:00:00  {url('AB-1')}\r\n"
            f"№2 01.01 00:00:01  {url('AB-2')}\r\n"
        ).encode("utf-8")
    )
    storage = make_storage(tmp_path, keep_days=2)
    # 1 января: 31.12 — вчерашняя запись, при keep_days=2 остаётся.
    assert storage.prune_old(date(2027, 1, 1)) == 0
    assert lines_of(links) == [
        f"№1 31.12 23:00:00  {url('AB-1')}",
        f"№2 01.01 00:00:01  {url('AB-2')}",
    ]
    # 2 января: 31.12 уже старше срока (позавчера), 01.01 — вчерашняя, остаётся.
    removed = storage.prune_old(date(2027, 1, 2))
    assert removed == 1
    assert lines_of(links) == [f"№1 01.01 00:00:01  {url('AB-2')}"]
    assert storage.next_number == 2


def test_numbering_when_url_regex_matches_only_source_test_crm_urls(tmp_path):
    # Как в test_crm/config.yaml: url_regex принимает 127.0.0.1, а в links.txt
    # пишутся постоянные ссылки supchat — нумерация и восстановление ID должны
    # работать и в этом случае.
    source_only_regex = re.compile(
        r"^https?://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?/"
        r"(?:chat|main/online)/(?P<id>[0-9a-fA-F]{24})(?:[/?#].*)?$"
    )
    id1 = "6b2d9acbba95aec6caf4e022"
    id2 = "6b2d4505ba95aec6cabc8a0d"
    saved1 = f"https://supchat.taxi.yandex-team.ru/chat/{id1}"
    saved2 = f"https://supchat.taxi.yandex-team.ru/chat/{id2}"
    links = tmp_path / "links.txt"
    w1, w2 = dt(TODAY, 9, 0, 0), dt(TODAY, 9, 5, 0)
    links.write_bytes(
        (
            f"№1 {stamp(w1)}  {saved1}\r\n"
            f"№2 {stamp(w2)}  {saved2}\r\n"
        ).encode("utf-8")
    )
    storage = LinkStorage(
        output_file=links,
        seen_file=tmp_path / "data" / "seen.json",
        url_re=source_only_regex,
        line_format=LINE_FORMAT,
        timestamp_format=TIMESTAMP_FORMAT,
    )
    assert lines_of(links) == [
        f"№1 {stamp(w1)}  {saved1}",
        f"№2 {stamp(w2)}  {saved2}",
    ]
    assert storage.is_seen(id1) and storage.is_seen(id2)
    assert storage.next_number == 3


def test_year_for_yearless_timestamp_is_inferred_around_today(tmp_path):
    storage = make_storage(tmp_path)
    assert storage._parse_timestamp("31.12 23:59:59", today=date(2027, 1, 1)) == datetime(2026, 12, 31, 23, 59, 59)
    assert storage._parse_timestamp("01.01 00:00:00", today=date(2027, 1, 1)) == datetime(2027, 1, 1, 0, 0, 0)
    assert storage._parse_timestamp("26.12 09:00:00", today=date(2026, 12, 26)) == datetime(2026, 12, 26, 9, 0, 0)
    assert storage._parse_timestamp("29.02 12:00:00", today=date(2024, 2, 29)) == datetime(2024, 2, 29, 12, 0, 0)
    assert storage._parse_timestamp("не дата", today=date(2026, 12, 26)) is None


def test_custom_formats_keep_working(tmp_path):
    # Старый формат «YYYY-MM-DD HH:MM:SS  №N  URL» продолжает работать.
    old_storage = make_storage(
        tmp_path / "old",
        line_format="{timestamp}  №{number}  {url}",
        timestamp_format="%Y-%m-%d %H:%M:%S",
    )
    line = old_storage.add_new("AB-1", url("AB-1"), when=datetime(2026, 12, 26, 9, 0, 0))
    assert line == f"2026-12-26 09:00:00  №1  {url('AB-1')}"

    # Формат без {number} — без номера, как раньше.
    plain = make_storage(
        tmp_path / "plain",
        line_format="{timestamp}  {url}",
        timestamp_format=TIMESTAMP_FORMAT,
    )
    when = dt(TODAY, 9, 0, 0)
    line = plain.add_new("AB-1", url("AB-1"), when=when)
    assert line == f"{stamp(when)}  {url('AB-1')}"


def test_keep_days_two_keeps_yesterday_and_deletes_older(tmp_path):
    storage = make_storage(tmp_path, keep_days=2)
    day_before = TODAY - timedelta(days=2)
    when_old = dt(day_before, 10, 0, 0)
    when_y = dt(YESTERDAY, 10, 0, 0)
    when_t = dt(TODAY, 9, 0, 0)

    storage.add_new("AB-1", url("AB-1"), when=when_old)
    storage.add_new("AB-2", url("AB-2"), when=when_y)
    line3 = storage.add_new("AB-3", url("AB-3"), when=when_t)

    assert line3 == expected(2, when_t, "AB-3")
    assert lines_of(tmp_path / "links.txt") == [
        expected(1, when_y, "AB-2"),
        expected(2, when_t, "AB-3"),
    ]
    # ID удалённой записи остаётся в памяти дедупликации.
    assert storage.is_seen("AB-1")
    assert storage.next_number == 3


def test_keep_days_three_keeps_two_previous_days(tmp_path):
    storage = make_storage(tmp_path, keep_days=3)
    d3 = TODAY - timedelta(days=3)
    d2 = TODAY - timedelta(days=2)
    d1 = YESTERDAY
    w3, w2, w1, wt = dt(d3, 10), dt(d2, 10), dt(d1, 10), dt(TODAY, 10)
    storage.add_new("AB-1", url("AB-1"), when=w3)
    storage.add_new("AB-2", url("AB-2"), when=w2)
    storage.add_new("AB-3", url("AB-3"), when=w1)
    line4 = storage.add_new("AB-4", url("AB-4"), when=wt)

    assert line4 == expected(3, wt, "AB-4")
    assert lines_of(tmp_path / "links.txt") == [
        expected(1, w2, "AB-2"),
        expected(2, w1, "AB-3"),
        expected(3, wt, "AB-4"),
    ]
    assert storage.next_number == 4


def test_set_keep_days_prunes_immediately(tmp_path):
    storage = make_storage(tmp_path, keep_days=3)
    w_y = dt(YESTERDAY, 10)
    w_t = dt(TODAY, 9)
    storage.add_new("AB-1", url("AB-1"), when=dt(YESTERDAY - timedelta(days=1), 10))
    storage.add_new("AB-2", url("AB-2"), when=w_y)
    storage.add_new("AB-3", url("AB-3"), when=w_t)
    lines = lines_of(tmp_path / "links.txt")
    assert len(lines) == 3
    assert lines[0].endswith(f"  {url('AB-1')}")
    assert lines[1].endswith(f"  {url('AB-2')}")
    assert lines[2].endswith(f"  {url('AB-3')}")
    # Вчерашняя и позавчерашняя записи ещё в файле (keep_days=3).

    removed = storage.set_keep_days(1)
    assert removed == 2
    assert storage.keep_days == 1
    assert lines_of(tmp_path / "links.txt") == [expected(1, w_t, "AB-3")]
    assert storage.next_number == 2

    with pytest.raises(ValueError):
        storage.set_keep_days(0)


def test_keep_days_defaults_to_one(tmp_path):
    storage = make_storage(tmp_path)
    assert storage.keep_days == 1
    with pytest.raises(ValueError):
        make_storage(tmp_path, keep_days=0)


def test_migrate_on_load_false_does_not_modify_file(tmp_path):
    # Так работает --check-url: файл читается для расчёта номера, но не меняется.
    links = tmp_path / "links.txt"
    raw = (
        f"2026-12-26 09:00:00  {url('AB-1')}\r\n"
        f"2026-12-26 09:05:00  {url('AB-2')}\r\n"
    ).encode("utf-8")
    links.write_bytes(raw)
    storage = LinkStorage(
        output_file=links,
        seen_file=tmp_path / "data" / "seen.json",
        url_re=REGEX,
        line_format=LINE_FORMAT,
        timestamp_format=TIMESTAMP_FORMAT,
        migrate_on_load=False,
    )
    assert links.read_bytes() == raw
    assert storage.next_number == 3
    when = dt(TODAY, 9, 10, 0)
    assert storage.format_line("AB-3", url("AB-3"), when=when) == expected(3, when, "AB-3")


def test_preview_ignores_records_older_than_keep_days(tmp_path):
    links = tmp_path / "links.txt"
    raw = f"№1 {stamp(dt(YESTERDAY, 10))}  {url('AB-1')}\r\n".encode("utf-8")
    links.write_bytes(raw)
    storage = LinkStorage(
        output_file=links,
        seen_file=tmp_path / "data" / "seen.json",
        url_re=REGEX,
        line_format=LINE_FORMAT,
        timestamp_format=TIMESTAMP_FORMAT,
        keep_days=1,
        migrate_on_load=False,
    )
    assert storage.next_number == 2  # в файле пока есть вчерашняя запись
    when = dt(TODAY, 9, 0, 0)
    # А после очистки (как при реальной записи) новая запись получит №1.
    preview = Processor(storage, REGEX).preview_text(url("AB-2"), when=when)
    assert preview.line == expected(1, when, "AB-2")
    assert links.read_bytes() == raw


def test_check_url_cli_does_not_touch_links_file(tmp_path):
    from app.main import _storage_and_processor

    config = {
        "triggers": {"auto_uia": False, "hotkey": "", "clipboard_watch": False},
        "link": {
            "url_regex": REGEX.pattern,
            "save_url_template": "{url}",
        },
        "output": {
            "file": "links.txt",
            "line_format": LINE_FORMAT,
            "timestamp_format": TIMESTAMP_FORMAT,
            "keep_days": 1,
        },
        "logging": {"file": "monitor.log", "level": "INFO"},
    }
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    links = tmp_path / "links.txt"
    raw = f"2026-12-26 09:00:00  {url('AB-1')}\r\n".encode("utf-8")
    links.write_bytes(raw)

    loaded = load_config(config_path)
    need, preview = _storage_and_processor(loaded)
    assert links.read_bytes() == raw
    result = preview.preview_text(url("AB-2"), when=dt(TODAY, 9, 5))
    assert result.status == STATUS_SAVED
    assert result.line == expected(2, dt(TODAY, 9, 5), "AB-2")
    assert links.read_bytes() == raw
    assert not (tmp_path / "data" / "seen.json").exists()


def test_shipped_configs_use_new_line_format():
    for path in (
        ROOT / "config.yaml",
        ROOT / "dist" / "config.yaml",
        ROOT / "test_crm" / "config.yaml",
    ):
        config = load_config(path)
        assert config.output.line_format == "№{number} {timestamp}  {url}", path
        assert config.output.timestamp_format == "%d.%m %H:%M:%S", path
