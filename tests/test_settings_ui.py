import pytest

from app import settings_ui
from app.config import SettingsValues


def _make_root():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as exc:  # например, нет графической сессии
        pytest.skip(f"Tk недоступен: {exc}")
    root.withdraw()
    return root


def test_settings_dialog_initial_values_and_save():
    root = _make_root()
    try:
        current = SettingsValues(
            toast=True,
            sound=False,
            auto_uia=True,
            clipboard_watch=True,
            hotkey="F9",
            keep_days=2,
        )
        saved: list[SettingsValues] = []

        def on_save(values):
            saved.append(values)
            return None

        dialog = settings_ui.SettingsDialog(
            root, lambda: current, on_save, config_path="C:/work/config.yaml"
        )
        assert bool(dialog.var_toast.get()) is True
        assert bool(dialog.var_sound.get()) is False
        assert bool(dialog.var_auto.get()) is True
        assert bool(dialog.var_clipboard.get()) is True
        assert dialog.var_hotkey.get() == "F9"
        assert dialog.var_keep_days.get() == "2"

        # Меняем настройки, как пользователь: выключаем уведомления, звук,
        # автозахват и буфер, задаём другую горячую клавишу и срок хранения.
        dialog.var_toast.set(False)
        dialog.var_sound.set(True)
        dialog.var_auto.set(False)
        dialog.var_clipboard.set(False)
        dialog.var_hotkey.set("  Ctrl+Alt+L  ")
        dialog.var_keep_days.set(" 7 ")
        dialog.save()

        assert saved == [
            SettingsValues(
                toast=False,
                sound=True,
                auto_uia=False,
                clipboard_watch=False,
                hotkey="Ctrl+Alt+L",
                keep_days=7,
            )
        ]
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def test_settings_dialog_rejects_invalid_keep_days(monkeypatch):
    root = _make_root()
    errors: list[str] = []
    calls: list[SettingsValues] = []
    monkeypatch.setattr(
        settings_ui.messagebox,
        "showerror",
        lambda title, message, **kwargs: errors.append(message),
    )
    try:
        dialog = settings_ui.SettingsDialog(
            root,
            lambda: SettingsValues(keep_days=2),
            lambda values: calls.append(values) or None,
        )
        for bad in ("0", "-3", "abc", ""):
            dialog.var_keep_days.set(bad)
            dialog.save()
            assert calls == []
            assert errors and "Срок хранения" in errors[-1]
        assert root.winfo_exists() == 1
        dialog.cancel()
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def test_settings_dialog_save_error_keeps_window_open(monkeypatch):
    root = _make_root()
    errors: list[str] = []
    monkeypatch.setattr(
        settings_ui.messagebox,
        "showerror",
        lambda title, message, **kwargs: errors.append(message),
    )
    try:
        dialog = settings_ui.SettingsDialog(
            root,
            lambda: SettingsValues(),
            lambda values: "Некорректная горячая клавиша: пример ошибки",
        )
        dialog.var_hotkey.set("плохо")
        dialog.save()
        assert errors == ["Некорректная горячая клавиша: пример ошибки"]
        assert root.winfo_exists() == 1
        dialog.cancel()
    finally:
        try:
            root.destroy()
        except Exception:
            pass
