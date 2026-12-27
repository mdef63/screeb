"""Обработка кандидата: нормализация → шаблон → запись."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from .links import TicketLink, extract_ticket, normalize_url
from .storage import LinkStorage

STATUS_SAVED = "saved"
STATUS_INVALID = "invalid"  # это URL, но не ссылка на обращение
STATUS_NOT_URL = "not_url"  # вообще не похоже на ссылку


@dataclass(frozen=True)
class ProcessResult:
    status: str
    message: str
    ticket_id: str | None = None
    url: str | None = None
    line: str | None = None


class Processor:
    def __init__(
        self,
        storage: LinkStorage,
        url_re: re.Pattern[str],
        save_url_template: str = "{url}",
    ) -> None:
        self._storage = storage
        self._url_re = url_re
        self._save_url_template = save_url_template

    def _prepare(self, raw: str | None) -> tuple[ProcessResult | None, TicketLink | None]:
        """Нормализовать вход и построить ссылку для сохранения."""
        url = normalize_url(raw)
        if url is None:
            return ProcessResult(STATUS_NOT_URL, "Не похоже на ссылку"), None
        link = extract_ticket(url, self._url_re)
        if link is None:
            return ProcessResult(STATUS_INVALID, "Это не ссылка на обращение", url=url), None
        # В браузере чат открыт как /main/online/<id>, а сохраняем ссылку
        # из save_url_template (например, постоянную /chat/<id>).
        saved_url = self._save_url_template.format(id=link.id, url=link.url)
        return None, TicketLink(id=link.id, url=saved_url)

    def process_text(self, raw: str | None) -> ProcessResult:
        """Обработать строку и записать её (повторный ID тоже сохраняется)."""
        error, link = self._prepare(raw)
        if error is not None:
            return error
        assert link is not None
        line = self._storage.add_new(link.id, link.url)
        return ProcessResult(
            STATUS_SAVED,
            f"Сохранено: {link.id}",
            ticket_id=link.id,
            url=link.url,
            line=line,
        )

    def preview_text(self, raw: str | None, when: datetime | None = None) -> ProcessResult:
        """То же, что process_text, но без изменения файлов (для --check-url)."""
        error, link = self._prepare(raw)
        if error is not None:
            return error
        assert link is not None
        line = self._storage.format_line(link.id, link.url, when)
        return ProcessResult(
            STATUS_SAVED,
            f"Будет сохранено: {link.id}",
            ticket_id=link.id,
            url=link.url,
            line=line,
        )
