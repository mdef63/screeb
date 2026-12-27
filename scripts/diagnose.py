"""Диагностика: что программа видит в активном окне браузера.

Порядок работы:
  1. Откройте в браузере обращение (адресная строка должна быть видна).
  2. Запустите:  .venv\\Scripts\\python.exe scripts\\diagnose.py --wait 5
     (или --now, если запускаете из окна, которое уже не нужно).
  3. Переключитесь в окно браузера и подождите окончания отсчёта.
  4. Скрипт покажет: процесс/заголовок окна, что прочитал UI Automation,
     какие ещё поля Edit/ComboBox есть в окне, и совпала ли ссылка с url_regex.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import ConfigError, load_config  # noqa: E402
from app.links import extract_ticket, normalize_url  # noqa: E402
from app.uia import diagnose  # noqa: E402
from app.winapi import get_foreground_window_info, is_browser_process  # noqa: E402


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="Диагностика чтения адресной строки через UI Automation")
    parser.add_argument("--config", default=None, help="путь к config.yaml")
    parser.add_argument("--wait", type=float, default=3.0, help="сколько секунд ждать до замера (по умолчанию 3)")
    parser.add_argument("--now", action="store_true", help="замерить текущее активное окно без ожидания")
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2

    if not args.now and args.wait > 0:
        print(
            f"Переключитесь в окно браузера с открытым обращением. "
            f"Диагностика начнётся через {args.wait:.0f} с…"
        )
        try:
            for remaining in range(int(args.wait), 0, -1):
                print(f"  … {remaining}")
                time.sleep(1)
        except KeyboardInterrupt:
            print("Отменено.")
            return 1

    info = get_foreground_window_info()
    allowed = is_browser_process(info.process, config.triggers.allowed_browsers)
    print()
    print(f"Активное окно: hwnd=0x{info.hwnd:X} процесс={info.process or '?'}")
    print(f"Заголовок: {info.title!r}")
    print(f"Браузер из allowed_browsers: {'да' if allowed else 'нет'}")

    data = diagnose(info.hwnd)
    address_bar = data.get("address_bar")
    print(f"UI Automation, адресная строка: {address_bar!r}")
    if data.get("error"):
        print(f"Ошибка UIA: {data['error']}")

    controls = data.get("controls", [])
    if controls:
        print(f"Найденные поля Edit/ComboBox ({len(controls)}):")
        for c in controls[:25]:
            value = (c["value"] or "").replace("\n", " ")
            print(
                f"  type={c['type']} name={c['name']!r} "
                f"automation_id={c['automation_id']!r} class={c['class']!r} "
                f"value={value[:140]!r}"
            )

    if address_bar:
        normalized = normalize_url(address_bar)
        link = extract_ticket(normalized, config.url_re) if normalized else None
        print(f"Нормализовано: {normalized!r}")
        if link:
            print(f"Совпадение с url_regex: ДА, ID={link.id}")
        else:
            print("Совпадение с url_regex: НЕТ (проверьте link.url_regex в config.yaml)")
    print()
    print("Если адресная строка не найдена или ссылка не совпала — пришлите этот вывод.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
