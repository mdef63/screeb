from pathlib import Path

import pytest
import yaml

from app import main as main_module
from app import uia
from app.config import SettingsValues, load_config
from app.main import App
from app.winapi import WindowInfo

REGEX = (
    r"^https?://(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?/"
    r"(?:chat|main/online)/(?P<id>[0-9a-fA-F]{24})(?:[/?#].*)?$"
)
ID_A = "a" * 24
ID_B = "b" * 24
URL_A = f"http://127.0.0.1:8765/main/online/{ID_A}"
URL_B = f"http://127.0.0.1:8765/main/online/{ID_B}"
URL_LIST = "http://127.0.0.1:8765/main/online"


def make_app(tmp_path: Path) -> App:
    config = {
        "triggers": {
            "auto_uia": False,
            "hotkey": "",
            "clipboard_watch": False,
            "allowed_browsers": ["browser.exe"],
        },
        "link": {
            "url_regex": REGEX,
            "save_url_template": "https://supchat.taxi.yandex-team.ru/chat/{id}",
        },
        "output": {
            "file": "links.txt",
            "line_format": "№{number} {timestamp}  {url}",
            "timestamp_format": "%d.%m %H:%M:%S",
            "keep_days": 1,
        },
        "logging": {"file": "logs/monitor.log", "level": "INFO"},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return App(load_config(path), use_tray=False)


def patch_browser(monkeypatch, urls: list[str]):
    monkeypatch.setattr(
        main_module,
        "get_foreground_window_info",
        lambda: WindowInfo(hwnd=123, pid=1, process="browser.exe", title="browser"),
    )
    monkeypatch.setattr(uia, "read_address_bar", lambda hwnd: urls[0])


def read_lines(tmp_path: Path) -> list[str]:
    path = tmp_path / "links.txt"
    if not path.exists():
        return []
    return path.read_bytes().decode("utf-8").splitlines()


def test_auto_does_not_resave_same_ticket_after_switching_to_other_tab(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    current = [URL_A]
    patch_browser(monkeypatch, current)

    def visit(url: str) -> None:
        current[0] = url
        app._handle_auto()

    visit(URL_A)
    assert len(read_lines(tmp_path)) == 1
    assert read_lines(tmp_path)[0].startswith("№1 ")
    assert read_lines(tmp_path)[0].endswith("/chat/" + ID_A)

    # Повторный опрос / событие с тем же адресом — без записи.
    visit(URL_A)
    assert len(read_lines(tmp_path)) == 1

    # Ушли на другую вкладку/сайт и вернулись на ту же вкладку с тикетом —
    # тикет тот же, повторно не сохраняем.
    visit("https://example.com/news")
    visit(URL_A)
    assert len(read_lines(tmp_path)) == 1

    # Список /main/online без ID — не тикет, последний ID не сбрасывается.
    visit(URL_LIST)
    visit(URL_A)
    assert len(read_lines(tmp_path)) == 1

    # Другой ID — сохраняем.
    visit(URL_B)
    lines = read_lines(tmp_path)
    assert len(lines) == 2
    assert lines[1].startswith("№2 ") and lines[1].endswith("/chat/" + ID_B)

    # Вернулся прежний тикет после другого ID — сохраняем снова (возврат).
    visit(URL_A)
    lines = read_lines(tmp_path)
    assert len(lines) == 3
    assert lines[2].startswith("№3 ") and lines[2].endswith("/chat/" + ID_A)
    assert [line.split(" ")[0] for line in lines] == ["№1", "№2", "№3"]
    assert app.storage.last_ticket_id == ID_A.upper()


def test_auto_skips_already_last_ticket_after_restart(tmp_path, monkeypatch):
    app1 = make_app(tmp_path)
    current = [URL_A]
    patch_browser(monkeypatch, current)
    app1._handle_auto()
    assert len(read_lines(tmp_path)) == 1

    # «Перезапуск»: новый App читает links.txt, где последний тикет — A.
    app2 = make_app(tmp_path)
    assert app2._last_auto_ticket_id == ID_A.upper()
    app2._handle_auto()  # браузер всё ещё показывает A
    assert len(read_lines(tmp_path)) == 1

    current[0] = URL_B
    app2._handle_auto()
    lines = read_lines(tmp_path)
    assert len(lines) == 2
    assert lines[1].startswith("№2 ") and lines[1].endswith("/chat/" + ID_B)


def test_saving_settings_does_not_trigger_duplicate_auto_save(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    current = [URL_A]
    patch_browser(monkeypatch, current)
    app._handle_auto()
    assert len(read_lines(tmp_path)) == 1

    # Сохранили настройки (как из окна «Настройки…»): _apply_settings сбрасывает
    # _last_auto_url, но последний сохранённый тикет должен помниться.
    err = app._apply_settings(
        SettingsValues(
            toast=False,
            sound=False,
            auto_uia=False,
            clipboard_watch=False,
            hotkey="",
            keep_days=1,
        )
    )
    assert err is None
    app._handle_auto()
    assert len(read_lines(tmp_path)) == 1

    current[0] = URL_B
    app._handle_auto()
    assert len(read_lines(tmp_path)) == 2


def test_manual_hotkey_and_clipboard_still_save_repeats(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    current = [URL_A]
    patch_browser(monkeypatch, current)
    app._handle_auto()
    assert len(read_lines(tmp_path)) == 1

    # Ручные триггеры (F9 / буфер) по-прежнему сохраняют повторный ID.
    result = app._process_candidate(URL_A, source="hotkey", manual=True)
    assert result is not None and result.status == "saved"
    result2 = app._process_candidate(URL_A, source="clipboard", manual=True)
    assert result2 is not None and result2.status == "saved"
    lines = read_lines(tmp_path)
    assert [line.split(" ")[0] for line in lines] == ["№1", "№2", "№3"]
    assert all(line.endswith("/chat/" + ID_A) for line in lines)
    # Автозахват после ручных сохранений того же тикета не добавляет дубль.
    current[0] = URL_A
    app._last_auto_url = None
    app._handle_auto()
    assert len(read_lines(tmp_path)) == 3
