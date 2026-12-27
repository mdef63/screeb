import itertools
import json
import logging
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from app.config import load_config
from app.main import App, _is_loopback_url
from app.processor import STATUS_INVALID, STATUS_SAVED, Processor
from app.storage import LinkStorage
from test_crm.server import (
    ID_RE,
    TicketFeed,
    create_server,
    generate_ticket_id,
    render_page,
)

ROOT = Path(__file__).resolve().parent.parent
TEST_CRM_DIR = ROOT / "test_crm"
TEST_CONFIG = TEST_CRM_DIR / "config.yaml"
PROD_CONFIG = ROOT / "config.yaml"

REAL_ID = "6b2d9acbba95aec6caf4e022"
SUPCHAT_CHAT = f"https://supchat.taxi.yandex-team.ru/chat/{REAL_ID}"
WHEN = datetime(2026, 12, 25, 12, 0, 0)


def hex_factory(start: int = 1):
    counter = itertools.count(start)
    return lambda: f"{next(counter):024x}"


def ids_list(start: int, count: int):
    return [f"{n:024x}" for n in range(start, start + count)]


# --------------------------------------------------------------------- конфиг
def test_test_crm_config_matches_local_urls_and_saves_supchat_chat(tmp_path):
    config = load_config(TEST_CONFIG)
    prod = load_config(PROD_CONFIG)
    assert config.link.save_url_template == prod.link.save_url_template
    assert config.output_file == (TEST_CRM_DIR / "links.txt").resolve()
    assert config.seen_file == (TEST_CRM_DIR / "data" / "seen.json").resolve()
    assert config.triggers.allowed_browsers == ("browser.exe",)

    storage = LinkStorage(
        output_file=tmp_path / "links.txt",
        seen_file=tmp_path / "data" / "seen.json",
        url_re=config.url_re,
    )
    processor = Processor(storage, config.url_re, config.link.save_url_template)

    for raw in (
        f"http://127.0.0.1:8765/main/online/{REAL_ID}",
        f"http://localhost:8765/chat/{REAL_ID}",
        f"127.0.0.1:8765/main/online/{REAL_ID}",
    ):
        result = processor.preview_text(raw, when=WHEN)
        assert result.status == STATUS_SAVED, raw
        assert result.url == SUPCHAT_CHAT
        assert result.line == f"№1 25.12 12:00:00  {SUPCHAT_CHAT}"

    # Адрес без ID, чужие сайты и реальный домен тестовым конфигом не принимаются.
    for raw in (
        "http://127.0.0.1:8765/main/online",
        "http://127.0.0.1:8765/main/online/",
        "http://127.0.0.1:8765/finished",
        "http://127.0.0.1:8765/other/" + REAL_ID,
        f"https://supchat.taxi.yandex-team.ru/main/online/{REAL_ID}",
    ):
        assert processor.preview_text(raw, when=WHEN).status == STATUS_INVALID, raw


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:8765/main/online/" + REAL_ID, True),
        ("http://localhost:8765/chat/" + REAL_ID, True),
        ("http://[::1]:8765/chat/" + REAL_ID, True),
        (SUPCHAT_CHAT, False),
        ("https://example.com/main/online/" + REAL_ID, False),
        (None, False),
        ("", False),
    ],
)
def test_is_loopback_url(url, expected):
    assert _is_loopback_url(url) is expected


def test_production_config_warns_when_test_crm_url_rejected(tmp_path, caplog):
    """Если открыта локальная CRM, а программа запущена с рабочим конфигом."""
    prod = load_config(PROD_CONFIG)
    data = {
        "triggers": {"auto_uia": False, "hotkey": "", "clipboard_watch": False},
        "link": {
            "url_regex": prod.link.url_regex,
            "save_url_template": prod.link.save_url_template,
        },
        "output": {
            "file": "links.txt",
            "line_format": prod.output.line_format,
            "timestamp_format": prod.output.timestamp_format,
        },
        "logging": {"file": "monitor.log", "level": "INFO"},
    }
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    app = App(load_config(config_path), use_tray=False)
    url = "http://127.0.0.1:8765/main/online/" + REAL_ID

    with caplog.at_level(logging.WARNING, logger="screeb"):
        app._process_candidate(url, source="auto", manual=False)

    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "127.0.0.1" in message and "test_crm\\config.yaml" in message
        for message in messages
    ), messages
    assert not (tmp_path / "links.txt").exists()


# --------------------------------------------------------------------- лента обращений
def test_generate_ticket_id_is_24_hex_and_unique():
    ids = {generate_ticket_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(ID_RE.fullmatch(ticket_id) for ticket_id in ids)


def test_default_feed_has_1000_unique_tickets():
    feed = TicketFeed()
    tickets = feed.snapshot()
    assert len(tickets) == 1000
    assert [t.number for t in tickets] == list(range(1, 1001))
    ids = [t.id for t in tickets]
    assert len(set(ids)) == 1000
    assert all(ID_RE.fullmatch(ticket_id) for ticket_id in ids)
    assert all(t.status == "pending" for t in tickets)

    current = feed.current
    assert current is not None
    assert current.id == ids[0] and current.number == 1
    state = feed.state()
    assert state["current"] == {"id": ids[0], "number": 1}
    assert state["total"] == 1000
    assert state["remaining"] == 1000
    assert state["completed"] == 0 and state["skipped"] == 0
    assert state["finished"] is False
    assert state["history"] == []
    assert feed.total == 1000 and feed.finished is False
    assert feed.number_of(ids[0]) == 1
    assert feed.number_of(ids[-1]) == 1000
    assert feed.number_of("f" * 24) is None


def test_complete_and_skip_hand_next_ticket_to_operator():
    ids = ids_list(1, 5)
    events: list[str] = []
    it = iter(ids)
    feed = TicketFeed(count=5, id_factory=lambda: next(it), on_event=events.append)

    first = feed.current
    assert first is not None and first.id == ids[0] and first.number == 1

    done = feed.complete()
    assert done is not None and done.id == ids[0] and done.status == "completed"
    assert feed.current is not None
    assert feed.current.id == ids[1] and feed.current.number == 2
    state = feed.state()
    assert state["current"] == {"id": ids[1], "number": 2}
    assert (state["completed"], state["skipped"], state["remaining"]) == (1, 0, 4)
    assert state["history"] == [{"id": ids[0], "number": 1, "status": "completed"}]
    assert state["revision"] == 1
    assert state["finished"] is False
    assert len(events) == 1 and ids[0] in events[0] and ids[1] in events[0]

    skipped = feed.skip()
    assert skipped is not None and skipped.id == ids[1] and skipped.status == "skipped"
    assert feed.current is not None and feed.current.id == ids[2]
    state = feed.state()
    assert state["current"] == {"id": ids[2], "number": 3}
    assert (state["completed"], state["skipped"], state["remaining"]) == (1, 1, 3)
    assert [h["id"] for h in state["history"]] == [ids[1], ids[0]]
    assert [h["status"] for h in state["history"]] == ["skipped", "completed"]
    assert state["revision"] == 2
    assert len(events) == 2

    assert feed.snapshot()[0].status == "completed"
    assert feed.snapshot()[1].status == "skipped"
    assert feed.snapshot()[2].status == "pending"


def test_skipped_ticket_returns_after_two_other_tickets():
    it = iter(ids_list(1, 5))
    feed = TicketFeed(count=5, id_factory=lambda: next(it))  # return_after=2
    assert feed.return_after == 2

    skipped = feed.skip()  # #1 пропущено -> #2
    assert skipped is not None and skipped.status == "skipped"
    assert feed.current is not None and feed.current.id == ids_list(2, 1)[0]  # #2
    state = feed.state()
    assert (state["completed"], state["skipped"], state["remaining"]) == (0, 1, 4)

    feed.complete()  # #2 -> #3
    assert feed.current.id == ids_list(3, 1)[0]
    state = feed.state()
    assert (state["completed"], state["skipped"], state["remaining"]) == (1, 1, 3)

    feed.complete()  # #3 -> возврат #1 (после двух других: #2 и #3)
    returned = feed.current
    assert returned is not None
    assert returned.id == ids_list(1, 1)[0]
    assert returned.number == 1
    assert returned.status == "skipped"
    assert returned.returned is True
    state = feed.state()
    assert state["current"] == {"id": ids_list(1, 1)[0], "number": 1}
    assert (state["completed"], state["skipped"], state["remaining"]) == (2, 1, 2)
    assert [h["number"] for h in state["history"]] == [3, 2, 1]
    assert [h["status"] for h in state["history"]] == [
        "completed", "completed", "skipped",
    ]

    # Вернувшееся обращение выполнено: оно переходит из пропущенных в выполненные.
    done = feed.complete()
    assert done is not None and done.id == ids_list(1, 1)[0] and done.status == "completed"
    assert feed.current is not None and feed.current.id == ids_list(4, 1)[0]
    state = feed.state()
    assert (state["completed"], state["skipped"], state["remaining"]) == (3, 0, 2)
    assert state["history"][0]["id"] == ids_list(1, 1)[0]
    assert state["history"][0]["status"] == "completed"


def test_returned_ticket_is_not_returned_twice_and_queue_finishes():
    it = iter(ids_list(1, 4))
    feed = TicketFeed(count=4, id_factory=lambda: next(it), return_after=1)

    feed.skip()  # #1 пропущено; вернётся после одного другого
    assert feed.current.id == ids_list(2, 1)[0]
    feed.complete()  # #2 выполнено -> возврат #1
    assert feed.current.id == ids_list(1, 1)[0]
    assert feed.current.returned is True

    feed.skip()  # #1 пропущено повторно — второй раз не возвращается
    assert feed.current.id == ids_list(3, 1)[0]
    state = feed.state()
    assert (state["completed"], state["skipped"], state["remaining"]) == (1, 1, 2)

    feed.complete()  # #3 -> #4
    assert feed.current.id == ids_list(4, 1)[0]
    last = feed.complete()  # #4 -> очередь закончилась
    assert last is not None and last.status == "completed"
    assert feed.finished is True and feed.current is None
    state = feed.state()
    assert (state["completed"], state["skipped"], state["remaining"]) == (3, 1, 0)
    assert [h["number"] for h in state["history"]] == [4, 3, 1, 2, 1]
    assert [h["status"] for h in state["history"]] == [
        "completed", "completed", "skipped", "completed", "skipped",
    ]


def test_return_after_zero_disables_returns():
    it = iter(ids_list(1, 3))
    feed = TicketFeed(count=3, id_factory=lambda: next(it), return_after=0)
    feed.skip()  # #1 -> #2 (не вернётся)
    feed.complete()  # #2 -> #3
    feed.complete()  # #3 -> конец
    assert feed.finished is True and feed.current is None
    state = feed.state()
    assert (state["completed"], state["skipped"], state["remaining"]) == (2, 1, 0)
    assert [h["number"] for h in state["history"]] == [3, 2, 1]


def test_return_pending_ticket_after_fresh_queue_ends():
    it = iter(ids_list(1, 2))
    feed = TicketFeed(count=2, id_factory=lambda: next(it), return_after=2)
    feed.skip()  # #1 -> #2; #1 вернётся после двух других
    feed.complete()  # #2; свежих больше нет, но #1 ждёт возврата
    assert feed.current is not None
    assert feed.current.id == ids_list(1, 1)[0]
    assert feed.finished is False
    feed.complete()
    assert feed.finished is True
    state = feed.state()
    assert (state["completed"], state["skipped"], state["remaining"]) == (2, 0, 0)


def test_queue_finishes_and_stays_finished():
    it = iter(ids_list(1, 3))
    feed = TicketFeed(count=3, id_factory=lambda: next(it), return_after=0)
    feed.complete()
    feed.skip()
    last = feed.complete()
    assert last is not None and last.number == 3 and last.status == "completed"
    assert feed.current is None
    assert feed.finished is True

    state = feed.state()
    assert state["finished"] is True
    assert state["current"] is None
    assert state["remaining"] == 0
    assert (state["completed"], state["skipped"]) == (2, 1)
    assert [h["number"] for h in state["history"]] == [3, 2, 1]
    assert state["revision"] == 3

    # Нажатия после конца очереди ничего не меняют.
    assert feed.complete() is None
    assert feed.skip() is None
    assert feed.state()["revision"] == 3
    assert feed.state()["completed"] == 2


def test_history_is_limited_to_last_30():
    feed = TicketFeed(count=40, id_factory=hex_factory())
    for _ in range(35):
        feed.complete()
    state = feed.state()
    assert len(state["history"]) == 30
    assert state["history"][0]["number"] == 35
    assert state["history"][-1]["number"] == 6
    assert state["completed"] == 35
    assert state["remaining"] == 5


def test_reset_starts_new_series_with_new_ids():
    feed = TicketFeed(count=3, id_factory=hex_factory())
    old_ids = [t.id for t in feed.snapshot()]
    feed.complete()
    feed.skip()
    feed.reset()
    new_ids = [t.id for t in feed.snapshot()]
    assert len(new_ids) == 3 and len(set(new_ids)) == 3
    assert set(old_ids).isdisjoint(new_ids)

    state = feed.state()
    assert state["current"] == {"id": new_ids[0], "number": 1}
    assert state["total"] == 3
    assert state["remaining"] == 3
    assert state["completed"] == 0 and state["skipped"] == 0
    assert state["finished"] is False
    assert state["history"] == []
    assert state["revision"] == 3  # complete + skip + reset

    # Новая серия снова обрабатывается по кнопкам.
    assert feed.skip() is not None
    assert feed.current is not None and feed.current.id == new_ids[1]


def test_render_page_embeds_state_and_buttons():
    it = iter(ids_list(1, 3))
    feed = TicketFeed(count=3, id_factory=lambda: next(it))

    page = render_page(feed, "online", ids_list(1, 1)[0])
    assert "/*__INITIAL__*/null" not in page
    assert '"kind": "online"' in page
    assert '"number": 1' in page
    assert '"total": 3' in page
    assert '"remaining": 3' in page
    assert '"id": "' + ids_list(1, 1)[0] + '"' in page
    assert "Выполнить" in page and "Пропустить" in page
    assert 'id="complete-btn"' in page and 'id="skip-btn"' in page
    assert "/api/complete" in page and "/api/skip" in page and "/api/state" in page
    # ID и URL с ним не выводятся на странице: только случайный текст,
    # подсказка «ID есть только в адресной строке» и кнопка копирования для T3.
    assert 'id="online-url"' not in page
    assert 'id="saved-url"' not in page
    assert 'id="id-hidden"' in page
    assert "Случайный текст на странице (не ID)" in page
    assert "ID есть только в адресной строке браузера" in page
    assert "decoyText" in page

    chat = render_page(feed, "chat", ids_list(3, 1)[0])
    assert '"kind": "chat"' in chat
    assert '"number": 3' in chat

    finished = render_page(feed, "finished", None)
    assert '"kind": "finished"' in finished
    assert '"id": null' in finished


# --------------------------------------------------------------------- HTTP-сервер
def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.geturl(), response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.geturl(), exc.read().decode("utf-8")


def _post(url):
    request = urllib.request.Request(url, data=b"", method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


@pytest.fixture
def crm():
    # Без возвратов, чтобы проверять базовую очередь/API; возврат — в отдельных тестах.
    feed = TicketFeed(count=4, id_factory=hex_factory(), return_after=0)
    server = create_server("127.0.0.1", 0, feed)
    port = server.server_address[1]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", feed, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)
        assert not thread.is_alive()


def test_server_pages_and_redirect(crm):
    base, feed, _server = crm
    ids = ids_list(1, 4)
    assert feed.current is not None and feed.current.id == ids[0]

    status, final_url, body = _get(base + "/")
    assert status == 200
    assert final_url == f"{base}/main/online/{ids[0]}"
    assert "window.__INITIAL__ = {" in body
    assert f'"id": "{ids[0]}"' in body
    assert '"kind": "online"' in body
    assert '"total": 4' in body

    status, _, body = _get(f"{base}/main/online/{ids[0]}")
    assert status == 200 and '"kind": "online"' in body

    status, _, body = _get(f"{base}/chat/{ids[0]}")
    assert status == 200 and '"kind": "chat"' in body

    # `/main/online` без ID и `/finished`, пока очередь не кончилась, ведут к текущему.
    for path in ("/main/online", "/main/online/", "/finished"):
        status, final_url, _ = _get(base + path)
        assert status == 200, path
        assert final_url == f"{base}/main/online/{ids[0]}", path

    status, _, body = _get(f"{base}/api/state")
    assert status == 200
    data = json.loads(body)
    assert data["current"] == {"id": ids[0], "number": 1}
    assert data["total"] == 4 and data["remaining"] == 4
    assert data["history"] == [] and data["finished"] is False
    assert isinstance(data["session"], str) and data["session"]


def test_server_404_for_unknown_paths(crm):
    base, _feed, _server = crm
    for path in (
        "/unknown",
        "/main/online/not-an-id",
        "/chat/123",
        "/main/online/" + "z" * 24,
        "/api/complete",
    ):
        status, _, body = _get(base + path)
        assert status == 404, path
        assert "404" in body or "not found" in body


def test_complete_and_skip_api_advance_queue(crm):
    base, feed, _server = crm
    ids = ids_list(1, 4)
    assert feed.current is not None and feed.current.id == ids[0]

    status, data = _post(base + "/api/complete")
    assert status == 200
    assert data["current"] == {"id": ids[1], "number": 2}
    assert (data["completed"], data["skipped"], data["remaining"]) == (1, 0, 3)
    assert data["history"] == [{"id": ids[0], "number": 1, "status": "completed"}]
    assert data["revision"] == 1
    assert data["finished"] is False

    # Состояние на сервере совпадает с ответом API.
    _, _, body = _get(base + "/api/state")
    assert json.loads(body)["current"] == {"id": ids[1], "number": 2}

    status, data = _post(base + "/api/skip")
    assert status == 200
    assert data["current"] == {"id": ids[2], "number": 3}
    assert (data["completed"], data["skipped"], data["remaining"]) == (1, 1, 2)
    assert [h["id"] for h in data["history"]] == [ids[1], ids[0]]
    assert [h["status"] for h in data["history"]] == ["skipped", "completed"]
    assert data["revision"] == 2

    # Страница нового текущего обращения открывается с тем же ID.
    status, final_url, body = _get(base + "/")
    assert status == 200 and final_url == f"{base}/main/online/{ids[2]}"
    assert f'"id": "{ids[2]}"' in body


def test_queue_finishes_and_finished_page(crm):
    base, feed, _server = crm
    ids = ids_list(1, 4)

    for path in ("/api/complete", "/api/skip", "/api/complete"):
        status, data = _post(base + path)
        assert status == 200
        assert data["finished"] is False
    assert data["current"] == {"id": ids[3], "number": 4}

    status, data = _post(base + "/api/complete")
    assert status == 200
    assert data["finished"] is True
    assert data["current"] is None
    assert data["remaining"] == 0
    assert (data["completed"], data["skipped"]) == (3, 1)
    assert [h["id"] for h in data["history"]] == ids[::-1]
    assert [h["status"] for h in data["history"]] == [
        "completed", "completed", "skipped", "completed",
    ]

    status, final_url, body = _get(base + "/")
    assert status == 200
    assert final_url == f"{base}/finished"
    assert '"kind": "finished"' in body
    assert '"finished": true' in body

    status, _, body = _get(f"{base}/finished")
    assert status == 200 and "Все обращения обработаны" in body

    # Повторные нажатия после конца очереди ничего не меняют.
    revision = data["revision"]
    status, again = _post(base + "/api/complete")
    assert status == 200
    assert again["finished"] is True and again["revision"] == revision


def test_reset_api_starts_new_series(crm):
    base, feed, _server = crm
    first_ids = ids_list(1, 4)
    _post(base + "/api/complete")
    status, data = _post(base + "/api/reset")
    assert status == 200

    new_ids = ids_list(5, 4)
    new_current = data["current"]
    assert new_current is not None
    assert new_current["id"] == new_ids[0] and new_current["number"] == 1
    assert set(ids_list(1, 4)).isdisjoint(new_ids)

    assert data["total"] == 4 and data["remaining"] == 4
    assert data["completed"] == 0 and data["skipped"] == 0
    assert data["finished"] is False
    assert data["history"] == []
    assert data["revision"] == 2  # complete + reset

    status, final_url, body = _get(base + "/")
    assert status == 200 and final_url == f"{base}/main/online/{new_ids[0]}"
    assert f'"id": "{new_ids[0]}"' in body

    status, data = _post(base + "/api/skip")
    assert status == 200
    assert data["current"] == {"id": new_ids[1], "number": 2}
    assert data["skipped"] == 1 and data["history"][0]["id"] == new_ids[0]
    assert feed.current is not None and feed.current.id == new_ids[1]


def test_reset_after_finish_returns_to_work(crm):
    base, feed, _server = crm
    for _ in range(4):
        _post(base + "/api/complete")
    assert feed.finished is True
    status, data = _post(base + "/api/reset")
    assert status == 200
    assert data["finished"] is False
    assert data["current"] is not None and data["current"]["number"] == 1
    assert data["remaining"] == 4


def test_server_is_bound_to_localhost_only(crm):
    base, _feed, server = crm
    assert base.startswith("http://127.0.0.1:")
    assert server.server_address[0] == "127.0.0.1"


def test_docker_files_present_and_publish_localhost_port():
    dockerfile = TEST_CRM_DIR / "Dockerfile"
    compose = TEST_CRM_DIR / "docker-compose.yml"
    assert dockerfile.is_file()
    assert compose.is_file()

    docker_text = dockerfile.read_text(encoding="utf-8")
    assert "COPY server.py page.html" in docker_text
    assert '"--host", "0.0.0.0"' in docker_text
    assert "EXPOSE 8765" in docker_text

    compose_text = compose.read_text(encoding="utf-8")
    assert "127.0.0.1:8765:8765" in compose_text
    assert "test-crm" in compose_text
