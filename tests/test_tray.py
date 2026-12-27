import threading
import time

from app import tray as tray_module
from app.config import SettingsValues
from app.tray import TrayIcon


def test_tray_open_output_creates_missing_file(tmp_path, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(
        tray_module.os, "startfile", lambda path: opened.append(path), raising=False
    )
    output_file = tmp_path / "data" / "links.txt"
    icon = TrayIcon(
        config_path=tmp_path / "config.yaml",
        output_file=output_file,
        get_status=lambda: "",
        on_exit=lambda: None,
    )

    icon._on_open_output(None, None)  # type: ignore[arg-type]

    assert output_file.is_file()
    assert output_file.read_bytes() == b""
    assert opened == [str(output_file)]


def test_tray_notify_suppresses_windows_sound(tmp_path):
    from pystray import _win32

    calls: dict[str, object] = {}

    class FakeIcon:
        def _message(self, code, flags, **kwargs):
            calls.update(code=code, flags=flags, kwargs=kwargs)

        def notify(self, message, title):  # не должен вызываться
            raise AssertionError("использован обычный notify со звуком")

    icon = TrayIcon(
        config_path=tmp_path / "config.yaml",
        output_file=tmp_path / "links.txt",
        get_status=lambda: "",
        on_exit=lambda: None,
    )
    icon._icon = FakeIcon()

    icon.notify("Сохранено: AB-1", "Приёмник ссылок")

    assert calls["code"] == _win32.win32.NIM_MODIFY
    assert calls["flags"] == _win32.win32.NIF_INFO
    kwargs = calls["kwargs"]
    assert kwargs["szInfo"] == "Сохранено: AB-1"
    assert kwargs["szInfoTitle"] == "Приёмник ссылок"
    # NIIF_NOSOUND (0x10) запрещает системный звук тоста Windows.
    assert kwargs["dwInfoFlags"] & 0x10 == 0x10


def test_tray_notify_falls_back_to_plain_notify(tmp_path):
    calls: list[tuple[str, str]] = []

    class FakeIcon:
        def _message(self, code, flags, **kwargs):
            raise RuntimeError("pystray внутренний вызов недоступен")

        def notify(self, message, title):
            calls.append((message, title))

    icon = TrayIcon(
        config_path=tmp_path / "config.yaml",
        output_file=tmp_path / "links.txt",
        get_status=lambda: "",
        on_exit=lambda: None,
    )
    icon._icon = FakeIcon()

    icon.notify("Сохранено: AB-2", "Приёмник ссылок")

    assert calls == [("Сохранено: AB-2", "Приёмник ссылок")]


def test_tray_settings_callback_opens_dialog(tmp_path, monkeypatch):
    import app.settings_ui as settings_ui

    called: dict[str, object] = {}
    done = threading.Event()

    def fake_show_settings_dialog(get_values, on_save, config_path=""):
        called["get"] = get_values
        called["apply"] = on_save
        called["path"] = config_path
        done.set()

    monkeypatch.setattr(settings_ui, "show_settings_dialog", fake_show_settings_dialog)

    values = SettingsValues(toast=False, sound=False, auto_uia=False, clipboard_watch=False, hotkey="")

    def get_values():
        return values

    def apply_values(new_values):
        called["values"] = new_values
        return None

    icon = TrayIcon(
        config_path=tmp_path / "config.yaml",
        output_file=tmp_path / "links.txt",
        get_status=lambda: "",
        on_exit=lambda: None,
        get_settings=get_values,
        apply_settings=apply_values,
    )

    icon._on_settings(None, None)  # type: ignore[arg-type]
    assert done.wait(2.0)
    assert called["get"] is get_values
    assert called["apply"] is apply_values
    assert called["path"] == str(tmp_path / "config.yaml")

    # Второй клик, пока окно открыто, не запускает ещё одно окно.
    icon._on_settings(None, None)  # type: ignore[arg-type]
    time.sleep(0.05)
    assert icon._settings_open is False  # фейковый диалог уже завершился

    # Без callback'ов пункт настроек ничего не делает.
    plain = TrayIcon(
        config_path=tmp_path / "config.yaml",
        output_file=tmp_path / "links.txt",
        get_status=lambda: "",
        on_exit=lambda: None,
    )
    plain._on_settings(None, None)  # type: ignore[arg-type]
