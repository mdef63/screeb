"""Чтение адресной строки активного окна браузера через Windows UI Automation.

Читается только UI-элемент адресной строки:
  - Chromium (Chrome, Edge, Brave, Opera) — EditControl с ClassName OmniboxViewViews;
  - Яндекс Браузер (browser.exe) — EditControl с ClassName SmartboxEditField.
Содержимое страниц, история, профиль и сеть не затрагиваются.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Iterator

import uiautomation as auto

from .winapi import (
    WindowInfo,
    get_foreground_window_info,
    get_window_info,
    is_browser_process,
)

logger = logging.getLogger("screeb.uia")

ADDRESS_BAR_CLASS = "OmniboxViewViews"
YANDEX_ADDRESS_BAR_CLASS = "SmartboxEditField"
ADDRESS_BAR_CLASSES = (ADDRESS_BAR_CLASS, YANDEX_ADDRESS_BAR_CLASS)
_ADDRESS_NAME_HINTS = ("address", "адресн", "search bar", "панель поиска", "omni")

# Не ждать подолгу, если элемента нет (глобальная настройка библиотеки).
auto.SetGlobalSearchTimeout(0.5)
# Библиотека по умолчанию пишет свой журнал в @AutomationLog.txt рядом с
# рабочей папкой — отключаем, у нас свой журнал (logs/monitor.log).
try:
    auto.Logger.SetLogFile("")
except Exception:
    pass


@dataclass(frozen=True)
class CaptureResult:
    status: str  # "ok" | "not_browser" | "uia_failed"
    url: str | None = None
    window: WindowInfo | None = None


def _value_of(control: Any) -> str | None:
    try:
        pattern = control.GetPattern(auto.PatternId.ValuePattern)
        if pattern is None:
            return None
        value = pattern.Value
        return value if isinstance(value, str) else None
    except Exception:
        return None


def _iter_controls(root: Any, max_depth: int = 10, max_count: int = 3000) -> Iterator[Any]:
    """Обход дерева UI-элементов в ширину (с ограничениями)."""
    queue: list[tuple[Any, int]] = [(root, 0)]
    visited = 0
    while queue and visited < max_count:
        control, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        try:
            children = control.GetChildren()
        except Exception:
            continue
        for child in children:
            visited += 1
            if visited > max_count:
                break
            yield child
            queue.append((child, depth + 1))


def read_address_bar(hwnd: int) -> str | None:
    """Прочитать значение адресной строки окна браузера.

    Возвращает строку как её отдаёт UIA (может быть без схемы) или None.
    """
    if not hwnd:
        return None
    try:
        root = auto.ControlFromHandle(hwnd)
    except Exception as exc:
        logger.debug("UIA: ControlFromHandle не сработал: %s", exc)
        return None
    if root is None:
        return None

    # 1) Быстрый прямой поиск по известным классам адресной строки:
    #    Chromium (Chrome, Edge, Brave, Opera) и Яндекс Браузер (browser.exe).
    for address_class in ADDRESS_BAR_CLASSES:
        try:
            edit = root.EditControl(searchDepth=14, ClassName=address_class)
            if edit.Exists(0.05):
                value = _value_of(edit)
                if value:
                    return value
        except Exception as exc:
            logger.debug(
                "UIA: прямой поиск адресной строки (%s) не сработал: %s",
                address_class,
                exc,
            )

    # 2) Универсальный (медленнее) обход дерева в поиске Edit/ComboBox
    #    с «адресным» именем или классом.
    try:
        for control in _iter_controls(root):
            try:
                if control.ControlTypeName not in ("EditControl", "ComboBoxControl"):
                    continue
                name = (control.Name or "").lower()
                cls = (control.ClassName or "").lower()
                if (
                    any(h in name for h in _ADDRESS_NAME_HINTS)
                    or "omnibox" in cls
                    or "smartbox" in cls
                    or "urlbar" in cls
                ):
                    value = _value_of(control)
                    if value:
                        return value
            except Exception:
                continue
    except Exception as exc:
        logger.debug("UIA: обход дерева не сработал: %s", exc)
    return None


def capture_active_browser_url(allowed_browsers: tuple[str, ...] | list[str]) -> CaptureResult:
    """Прочитать URL активной вкладки, если на переднем плане разрешённый браузер."""
    info = get_foreground_window_info()
    if not info.hwnd or not is_browser_process(info.process, allowed_browsers):
        return CaptureResult("not_browser", window=info)
    url = read_address_bar(info.hwnd)
    if not url:
        return CaptureResult("uia_failed", window=info)
    return CaptureResult("ok", url=url, window=info)


def diagnose(hwnd: int | None = None) -> dict[str, Any]:
    """Диагностика для scripts/diagnose.py: окно + все Edit/ComboBox-элементы."""
    if hwnd is None:
        hwnd = get_foreground_window_info().hwnd
    info = get_window_info(hwnd)
    result: dict[str, Any] = {
        "window": {
            "hwnd": info.hwnd,
            "pid": info.pid,
            "process": info.process,
            "title": info.title,
        },
        "address_bar": read_address_bar(hwnd),
        "controls": [],
    }
    if not hwnd:
        return result
    try:
        root = auto.ControlFromHandle(hwnd)
    except Exception as exc:
        result["error"] = str(exc)
        return result
    if root is None:
        result["error"] = "ControlFromHandle вернул None"
        return result
    try:
        for control in _iter_controls(root, max_depth=10, max_count=3000):
            try:
                ctype = control.ControlTypeName
                if ctype not in ("EditControl", "ComboBoxControl"):
                    continue
                name = control.Name or ""
                aid = control.AutomationId or ""
                cls = control.ClassName or ""
                value = _value_of(control) or ""
                if (
                    value
                    or any(h in name.lower() for h in _ADDRESS_NAME_HINTS)
                    or "omni" in cls.lower()
                    or "smartbox" in cls.lower()
                ):
                    result["controls"].append(
                        {
                            "type": ctype,
                            "name": name,
                            "automation_id": aid,
                            "class": cls,
                            "value": value,
                        }
                    )
            except Exception:
                continue
    except Exception as exc:
        result["error"] = str(exc)
    return result
