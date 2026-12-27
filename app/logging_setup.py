"""Настройка журнала: файл + консоль (если она есть)."""
from __future__ import annotations

import logging
import sys
from pathlib import Path


def setup_logging(log_file: str | Path, level: str = "INFO") -> None:
    path = Path(log_file)
    path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    # Под pythonw (запуск без консоли) sys.stderr = None — тогда только файл.
    if sys.stderr is not None:
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)

    # Библиотеки любят писать служебные сообщения в лог — приглушаем.
    logging.getLogger("uiautomation").setLevel(logging.ERROR)
    logging.getLogger("comtypes").setLevel(logging.WARNING)
