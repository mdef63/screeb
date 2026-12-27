"""Минимальное окно настроек программы (tkinter).

Открывается из трея пунктом «Настройки…». Позволяет без правки config.yaml
включить/выключить уведомления и звук, автозахват, буфер обмена и изменить
горячую клавишу. Изменения сохраняются в config.yaml и применяются сразу.
"""
from __future__ import annotations

import logging
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from .config import SettingsValues

logger = logging.getLogger("screeb.settings_ui")


class SettingsDialog:
    """Окно настроек (создаётся в отдельном потоке, живёт до закрытия)."""

    def __init__(
        self,
        root: tk.Tk,
        get_values: Callable[[], SettingsValues],
        on_save: Callable[[SettingsValues], str | None],
        config_path: str = "",
    ) -> None:
        self.root = root
        self._on_save = on_save
        values = get_values()

        root.title("Приёмник ссылок — Настройки")
        root.resizable(False, False)

        self.var_toast = tk.BooleanVar(value=values.toast)
        self.var_sound = tk.BooleanVar(value=values.sound)
        self.var_auto = tk.BooleanVar(value=values.auto_uia)
        self.var_clipboard = tk.BooleanVar(value=values.clipboard_watch)
        self.var_hotkey = tk.StringVar(value=values.hotkey)
        self.var_keep_days = tk.StringVar(value=str(values.keep_days))

        frame = ttk.Frame(root, padding=(18, 16, 18, 14))
        frame.grid(row=0, column=0, sticky="nsew")

        ttk.Label(frame, text="Уведомления", font=("Segoe UI", 10, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Checkbutton(
            frame,
            text="Показывать уведомления (всплывающие сообщения)",
            variable=self.var_toast,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 2))
        ttk.Checkbutton(
            frame,
            text="Звук при сохранении (тосты показываются без звука)",
            variable=self.var_sound,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 10))

        ttk.Separator(frame, orient="horizontal").grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(0, 10)
        )

        ttk.Label(frame, text="Захват ссылок", font=("Segoe UI", 10, "bold")).grid(
            row=4, column=0, columnspan=2, sticky="w"
        )
        ttk.Checkbutton(
            frame,
            text="Автозахват по адресной строке (T1)",
            variable=self.var_auto,
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 2))
        ttk.Checkbutton(
            frame,
            text="Пассивный буфер обмена (T3)",
            variable=self.var_clipboard,
        ).grid(row=6, column=0, columnspan=2, sticky="w")

        ttk.Label(frame, text="Горячая клавиша (T2):").grid(
            row=7, column=0, sticky="w", pady=(10, 0)
        )
        self.entry_hotkey = ttk.Entry(frame, textvariable=self.var_hotkey, width=18)
        self.entry_hotkey.grid(row=7, column=1, sticky="w", padx=(10, 0), pady=(10, 0))
        self.entry_hotkey.bind("<Return>", lambda _event: self.save())
        ttk.Label(
            frame,
            text="Например: F9 или Ctrl+Alt+L. Пустое поле — выключить.",
            foreground="#64748b",
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(3, 10))

        ttk.Separator(frame, orient="horizontal").grid(
            row=9, column=0, columnspan=2, sticky="ew", pady=(0, 10)
        )

        ttk.Label(frame, text="Файл links.txt", font=("Segoe UI", 10, "bold")).grid(
            row=10, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(frame, text="Хранить записи, дней:").grid(
            row=11, column=0, sticky="w", pady=(6, 0)
        )
        self.spin_keep_days = ttk.Spinbox(
            frame, from_=1, to=365, textvariable=self.var_keep_days, width=8
        )
        self.spin_keep_days.grid(
            row=11, column=1, sticky="w", padx=(10, 0), pady=(6, 0)
        )
        ttk.Label(
            frame,
            text="1 — только сегодняшние; 2 — сегодня и вчера; и т.д.",
            foreground="#64748b",
        ).grid(row=12, column=0, columnspan=2, sticky="w", pady=(3, 10))

        if config_path:
            ttk.Label(
                frame,
                text=f"Файл настроек: {config_path}",
                foreground="#64748b",
                wraplength=470,
                justify="left",
            ).grid(row=13, column=0, columnspan=2, sticky="w", pady=(0, 12))

        buttons = ttk.Frame(frame)
        buttons.grid(row=14, column=0, columnspan=2, sticky="e")
        self.save_button = ttk.Button(
            buttons, text="Сохранить", command=self.save, default="active"
        )
        self.save_button.grid(row=0, column=0, padx=(0, 8))
        self.cancel_button = ttk.Button(buttons, text="Отмена", command=self.cancel)
        self.cancel_button.grid(row=0, column=1)

        root.bind("<Escape>", lambda _event: self.cancel())
        root.protocol("WM_DELETE_WINDOW", self.cancel)

    def values(self) -> SettingsValues:
        raw_days = self.var_keep_days.get().strip()
        try:
            keep_days = int(raw_days)
        except ValueError as exc:
            raise ValueError(
                "Срок хранения должен быть целым числом дней (1, 2, 3, …)"
            ) from exc
        if keep_days < 1:
            raise ValueError("Срок хранения должен быть не меньше 1 дня")
        return SettingsValues(
            toast=bool(self.var_toast.get()),
            sound=bool(self.var_sound.get()),
            auto_uia=bool(self.var_auto.get()),
            clipboard_watch=bool(self.var_clipboard.get()),
            hotkey=self.var_hotkey.get().strip(),
            keep_days=keep_days,
        )

    def save(self) -> None:
        try:
            error = self._on_save(self.values())
        except Exception as exc:
            logger.exception("Настройки: ошибка сохранения")
            messagebox.showerror(
                "Настройки",
                f"Не удалось сохранить настройки: {exc}",
                parent=self.root,
            )
            return
        if error:
            messagebox.showerror("Настройки", error, parent=self.root)
            return
        self.cancel()

    def cancel(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass


def _drop_topmost(root: tk.Tk) -> None:
    try:
        root.attributes("-topmost", False)
    except Exception:
        pass


def show_settings_dialog(
    get_values: Callable[[], SettingsValues],
    on_save: Callable[[SettingsValues], str | None],
    config_path: str = "",
) -> None:
    """Показать окно настроек и дождаться его закрытия (блокирующий вызов)."""
    root = tk.Tk()
    SettingsDialog(root, get_values, on_save, config_path=config_path)
    root.update_idletasks()
    width = root.winfo_reqwidth()
    height = root.winfo_reqheight()
    x = max(0, (root.winfo_screenwidth() - width) // 2)
    y = max(0, (root.winfo_screenheight() - height) // 2)
    root.geometry(f"+{x}+{y}")
    root.lift()
    root.attributes("-topmost", True)
    root.after(250, lambda: _drop_topmost(root))
    root.focus_force()
    root.mainloop()
