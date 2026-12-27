"""Хранилище: дописывание ссылок в links.txt и учёт уже виденных ID."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from .links import canonical_id, extract_ticket, extract_url_tokens

logger = logging.getLogger("screeb.storage")

# «Хвост» строки записи после даты/времени: необязательный номер «№N» и URL.
# Примеры: «  https://…» и «  №1  https://…».
_RECORD_TAIL_RE = re.compile(r"^\s*(?:№\s*\d+\s+)?(?P<url>https?://\S+)\s*$")
# Запасной разбор ID из сохранённой ссылки supchat: в тестовом конфиге
# url_regex рассчитан на адреса тестовой CRM (127.0.0.1), а в links.txt
# пишется постоянная ссылка supchat — её ID всё равно нужно узнавать.
_FALLBACK_ID_RE = re.compile(
    r"/(?:chat|main/online)/(?P<id>[0-9a-fA-F]{24})(?:[/?#]|$)"
)
# Форматы прошлых версий: «YYYY-MM-DD HH:MM:SS  [№N  ]URL». Их строки при
# запуске распознаются, очищаются по дате и переводятся в текущий формат.
_LEGACY_TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
_LEGACY_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
_LEGACY_RECORD_RE = re.compile(
    r"^(?P<stamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+"
    r"(?:№\s*\d+\s+)?(?P<url>https?://\S+)\s*$"
)


class LinkStorage:
    """Пишет строки в текстовый файл и помнит сохранённые ID.

    При старте состояние собирается из двух источников:
      1) data/seen.json;
      2) сам links.txt (ID, извлечённые из уже записанных ссылок).
    Порядок записи «сначала файл, потом состояние» + восстановление из файла
    гарантируют, что сбой между шагами не приведёт к дублю или потере.

    В файле хранятся записи за последние keep_days дней (по умолчанию 1 —
    только сегодняшние); более старые удаляются при старте, по таймеру
    в main.py и перед каждой новой записью.

    Если в line_format есть {number}, записи нумеруются по порядку: «№1 …»,
    «№2 …» и т.д. Номер — позиция записи в текущем links.txt (после
    автоочистки нумерация начинается с №1). Строки без даты/URL (добавленные
    вручную) не трогаются и в нумерации не учитываются.

    data/seen.json хранит список встречавшихся ID, но запись больше не
    блокирует: вернувшееся обращение с тем же ID сохраняется снова.
    """

    def __init__(
        self,
        output_file: str | Path,
        seen_file: str | Path,
        url_re: re.Pattern[str],
        line_format: str = "№{number} {timestamp}  {url}",
        timestamp_format: str = "%d.%m %H:%M:%S",
        keep_days: int = 1,
        migrate_on_load: bool = True,
    ) -> None:
        if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 1:
            raise ValueError("keep_days должен быть целым числом >= 1")
        self.output_file = Path(output_file)
        self.seen_file = Path(seen_file)
        self._url_re = url_re
        self._line_format = line_format
        self._has_number = "{number}" in line_format
        self._timestamp_format = timestamp_format
        self._keep_days = keep_days
        # Для --check-url: разбирать файл для расчёта номера, но не переписывать его.
        self._migrate_on_load = bool(migrate_on_load)
        self._timestamp_has_year = "%Y" in timestamp_format or "%y" in timestamp_format
        self._timestamp_length = len(
            datetime(2000, 1, 1, 0, 0, 0).strftime(timestamp_format)
        )
        before_timestamp = (
            line_format.split("{timestamp}", 1)[0]
            if "{timestamp}" in line_format
            else ""
        )
        self._timestamp_prefix_re = self._build_prefix_re(before_timestamp)
        self._lock = threading.RLock()
        self._seen: set[str] = set()
        self._next_number = 1
        self._last_ticket_id: str | None = None
        self._load()

    @staticmethod
    def _build_prefix_re(prefix: str) -> re.Pattern[str]:
        """Regex для текста перед {timestamp}: литералы + {number} → цифры."""
        parts = re.split(r"(\{(?:number|id|url)\})", prefix)
        pattern = "^"
        for part in parts:
            if not part:
                continue
            if part == "{number}":
                pattern += r"\d+"
            elif part in ("{id}", "{url}"):
                pattern += r"\S+"
            else:
                pattern += re.escape(part)
        return re.compile(pattern)

    # ------------------------------------------------------------------ загрузка
    def _load(self) -> None:
        if self.seen_file.exists():
            try:
                data = json.loads(self.seen_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    items = data.get("seen", [])
                elif isinstance(data, list):
                    items = data
                else:
                    items = []
                for item in items:
                    if isinstance(item, str) and item.strip():
                        self._seen.add(canonical_id(item))
            except (OSError, ValueError):
                # повреждённый seen.json не должен мешать запуску:
                # ниже подхватим ID из links.txt
                pass
        if self.output_file.exists():
            try:
                text = self.output_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            lines = text.splitlines()
            for line in lines:
                for url in extract_url_tokens(line):
                    ticket_id = self._ticket_id_for_url(url)
                    if ticket_id is not None:
                        self._seen.add(canonical_id(ticket_id))
            # Нумерация и приведение старых записей к текущему формату.
            new_lines, count, changed = self._renumber_lines(lines)
            self._next_number = count + 1
            self._last_ticket_id = self._last_record_id(new_lines)
            if changed and self._migrate_on_load and self._rewrite_locked(new_lines):
                logger.info(
                    "Файл %s пронумерован: записей %d", self.output_file, count
                )

    # ------------------------------------------------------------------ запросы
    @property
    def seen_count(self) -> int:
        with self._lock:
            return len(self._seen)

    @property
    def last_ticket_id(self) -> str | None:
        """ID последней записи в links.txt (для защиты от повторов в T1)."""
        with self._lock:
            return self._last_ticket_id

    @property
    def next_number(self) -> int:
        """Порядковый номер, который получит следующая новая запись."""
        with self._lock:
            return self._next_number

    @property
    def keep_days(self) -> int:
        """Сколько дней хранить записи в links.txt (1 — только сегодняшние)."""
        with self._lock:
            return self._keep_days

    def set_keep_days(self, keep_days: int) -> int:
        """Изменить срок хранения и сразу удалить устаревшие записи.

        Возвращает число удалённых записей.
        """
        if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 1:
            raise ValueError("keep_days должен быть целым числом >= 1")
        with self._lock:
            self._keep_days = keep_days
            return self._prune_old_locked(date.today())

    def is_seen(self, ticket_id: str) -> bool:
        with self._lock:
            return canonical_id(ticket_id) in self._seen

    def format_line(
        self,
        ticket_id: str,
        url: str,
        when: datetime | None = None,
        number: int | None = None,
    ) -> str:
        when = when or datetime.now()
        with self._lock:
            if number is None:
                # Для предпросмотра (--check-url): учитываем, что перед реальной
                # записью устаревшие записи будут удалены.
                number = self._preview_next_number_locked(when.date())
        return self._line_format.format(
            timestamp=when.strftime(self._timestamp_format),
            url=url,
            id=ticket_id,
            number=number,
        )

    def _preview_next_number_locked(self, today: date) -> int:
        """Номер, который получит запись после очистки файла на дату today."""
        if not self._has_number:
            return self._next_number
        if not self.output_file.exists():
            return 1
        try:
            text = self.output_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return self._next_number
        cutoff = today - timedelta(days=self._keep_days - 1)
        count = 0
        for line in text.splitlines():
            if not line.strip():
                continue
            record_when = self._line_datetime(line, today=today)
            if record_when is not None and record_when.date() < cutoff:
                continue
            if self._parse_record(line, today=today) is not None:
                count += 1
        return count + 1

    def ensure_output_file(self) -> None:
        """Создать пустой links.txt, если его ещё нет.

        Нужно, чтобы файл существовал сразу после запуска: его можно открыть
        из трея, даже пока не сохранено ни одной ссылки. Существующий файл
        не трогается.
        """
        with self._lock:
            if self.output_file.exists():
                return
            try:
                self.output_file.parent.mkdir(parents=True, exist_ok=True)
                with open(self.output_file, "a", encoding="utf-8", newline=""):
                    pass
            except OSError as exc:
                logger.warning(
                    "Не удалось создать %s: %s", self.output_file, exc
                )

    # ------------------------------------------------------------------ разбор строк
    def _parse_timestamp(
        self, stamp: str, today: date | None = None
    ) -> datetime | None:
        """Разобрать timestamp; если в формате нет года — подобрать год по today."""
        try:
            if self._timestamp_has_year:
                parsed = datetime.strptime(stamp, self._timestamp_format)
            else:
                # Високосный 2000 год, чтобы разбирался и «29.02» (strptime без
                # года в Python 3.13 считает год 1900 и падает на 29 февраля).
                parsed = datetime.strptime(
                    f"2000 {stamp}", f"%Y {self._timestamp_format}"
                )
        except ValueError:
            return None
        if self._timestamp_has_year:
            return parsed
        today = today or date.today()
        candidates: list[datetime] = []
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                candidates.append(parsed.replace(year=year))
            except ValueError:
                continue
        if not candidates:
            return None
        return min(candidates, key=lambda value: abs((value.date() - today).days))

    def _parse_current_parts(
        self, line: str, today: date | None = None
    ) -> tuple[datetime, str] | None:
        """(дата/время, хвост после него) для текущего line_format или None."""
        match = self._timestamp_prefix_re.match(line)
        if match is None:
            return None
        start = match.end()
        stamp = line[start:start + self._timestamp_length]
        when = self._parse_timestamp(stamp, today=today)
        if when is None:
            return None
        return when, line[start + self._timestamp_length:]

    def _ticket_id_for_url(self, url: str) -> str | None:
        """ID из URL: по url_regex, а для сохранённых ссылок supchat — запасной разбор."""
        link = extract_ticket(url, self._url_re)
        if link is not None:
            return link.id
        match = _FALLBACK_ID_RE.search(url)
        return match.group("id") if match is not None else None

    def _parse_legacy_record(self, line: str) -> tuple[datetime, str, str] | None:
        """Строка прошлых версий: «YYYY-MM-DD HH:MM:SS  [№N  ]URL»."""
        match = _LEGACY_RECORD_RE.match(line)
        if match is None:
            return None
        try:
            when = datetime.strptime(match.group("stamp"), _LEGACY_TIMESTAMP_FORMAT)
        except ValueError:
            return None
        url = match.group("url")
        ticket_id = self._ticket_id_for_url(url)
        if ticket_id is None:
            return None
        return when, url, ticket_id

    def _parse_record(
        self, line: str, today: date | None = None
    ) -> tuple[datetime, str, str] | None:
        """Разобрать строку-запись: [№N ]дата/время (№N) URL.

        Возвращает (когда, url, id) или None для строк без даты или без
        подходящего URL (ручные заметки и т.п.) — такие строки сохраняются
        как есть.
        """
        current = self._parse_current_parts(line, today=today)
        if current is not None:
            when, tail = current
            match = _RECORD_TAIL_RE.match(tail)
            if match is not None:
                url = match.group("url")
                ticket_id = self._ticket_id_for_url(url)
                if ticket_id is not None:
                    return when, url, ticket_id
        return self._parse_legacy_record(line)

    def _line_datetime(
        self, line: str, today: date | None = None
    ) -> datetime | None:
        """Дата/время строки для автоочистки (текущий или прошлый формат)."""
        current = self._parse_current_parts(line, today=today)
        if current is not None:
            return current[0]
        if _LEGACY_TIMESTAMP_RE.match(line):
            try:
                return datetime.strptime(line[:19], _LEGACY_TIMESTAMP_FORMAT)
            except ValueError:
                return None
        return None

    def _last_record_id(self, lines: list[str]) -> str | None:
        """ID последней распознанной записи в списке строк (или None)."""
        for line in reversed(lines):
            parsed = self._parse_record(line)
            if parsed is not None:
                return canonical_id(parsed[2])
        return None

    def _renumber_lines(self, lines: list[str]) -> tuple[list[str], int, bool]:
        """Пронумеровать записи по порядку (1..N) в текущем line_format.

        Возвращает (новые строки, число записей, были ли изменения).
        """
        if not self._has_number:
            count = sum(1 for line in lines if self._line_datetime(line) is not None)
            return list(lines), count, False

        result: list[str] = []
        count = 0
        changed = False
        for line in lines:
            parsed = self._parse_record(line)
            if parsed is None:
                result.append(line)
                continue
            when, url, ticket_id = parsed
            count += 1
            new_line = self.format_line(ticket_id, url, when=when, number=count)
            result.append(new_line)
            if new_line != line:
                changed = True
        return result, count, changed

    # ------------------------------------------------------------------ очистка по дате
    def prune_old(self, today: date | None = None) -> int:
        """Удалить из links.txt записи старше срока хранения (keep_days).

        keep_days=1 — хранятся только сегодняшние записи (вчерашние удаляются);
        keep_days=2 — сегодняшние и вчерашние; и т.д. today по умолчанию —
        сегодняшняя локальная дата. Строки без распознанной даты (например,
        добавленные вручную) сохраняются; оставшиеся записи нумеруются заново
        по порядку. Возвращает число удалённых записей.
        """
        with self._lock:
            return self._prune_old_locked(today or date.today())

    def _prune_old_locked(self, today: date) -> int:
        if not self.output_file.exists():
            self._next_number = 1
            self._last_ticket_id = None
            return 0
        try:
            text = self.output_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._next_number = 1
            self._last_ticket_id = None
            return 0
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning(
                "Не удалось прочитать %s для очистки устаревших записей: %s",
                self.output_file,
                exc,
            )
            return 0

        # Запись возраста keep_days дней и старше считается устаревшей.
        # keep_days=1 → cutoff = today (остаются только сегодняшние);
        # keep_days=2 → cutoff = вчера (остаются сегодняшние и вчерашние).
        cutoff = today - timedelta(days=self._keep_days - 1)
        kept: list[str] = []
        removed = 0
        for line in text.splitlines():
            if not line.strip():
                continue
            record_when = self._line_datetime(line, today=today)
            if record_when is not None and record_when.date() < cutoff:
                removed += 1
                continue
            kept.append(line)

        new_lines, count, changed = self._renumber_lines(kept)
        if removed == 0 and not changed:
            self._next_number = count + 1
            self._last_ticket_id = self._last_record_id(new_lines)
            return 0
        if not self._rewrite_locked(new_lines):
            return 0
        self._next_number = count + 1
        self._last_ticket_id = self._last_record_id(new_lines)
        if removed:
            logger.info(
                "Удалены устаревшие записи из %s: %d (осталось %d)",
                self.output_file,
                removed,
                len(new_lines),
            )
        elif changed:
            logger.info(
                "Файл %s пронумерован: записей %d", self.output_file, count
            )
        return removed

    def _rewrite_locked(self, lines: list[str]) -> bool:
        """Атомарно перезаписать links.txt (CRLF, UTF-8)."""
        tmp = self.output_file.with_name(self.output_file.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                for line in lines:
                    fh.write(line + "\r\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.output_file)
            return True
        except OSError as exc:
            # Например, файл открыт в другой программе, которая не даёт его
            # заменить. Попробуем ещё раз при следующей проверке/записи.
            logger.warning(
                "Не удалось перезаписать %s при очистке (возможно, файл открыт "
                "в другой программе): %s",
                self.output_file,
                exc,
            )
            try:
                tmp.unlink()
            except OSError:
                pass
            return False

    # ------------------------------------------------------------------ запись
    def add_new(
        self, ticket_id: str, url: str, when: datetime | None = None
    ) -> str:
        """Дописать строку с очередным номером.

        Обращение может вернуться, поэтому один и тот же ID сохраняется
        каждый раз заново (дедупликации по ID нет). Перед записью из файла
        удаляются записи старше срока хранения. Возвращает записанную строку.
        """
        with self._lock:
            effective_when = when or datetime.now()
            self._prune_old_locked(effective_when.date())
            number = self._next_number
            line = self.format_line(ticket_id, url, effective_when, number=number)
            self.output_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.output_file, "a", encoding="utf-8", newline="") as fh:
                fh.write(line + "\r\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._next_number = number + 1
            key = canonical_id(ticket_id)
            self._last_ticket_id = key
            if key not in self._seen:
                self._seen.add(key)
                self._save_seen()
            return line

    def _save_seen(self) -> None:
        self.seen_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seen": sorted(self._seen),
            "updated": datetime.now().isoformat(timespec="seconds"),
        }
        tmp = self.seen_file.with_name(self.seen_file.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.seen_file)
