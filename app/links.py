"""Работа со ссылками: нормализация URL, проверка по шаблону, извлечение ID."""
from __future__ import annotations

import re
from dataclasses import dataclass

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://")
_URL_TOKEN_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


@dataclass(frozen=True)
class TicketLink:
    """Ссылка на обращение, прошедшая шаблон url_regex."""

    id: str
    url: str


def normalize_url(raw: str | None) -> str | None:
    """Привести значение из адресной строки/буфера к виду https://...

    Возвращает None, если это не похоже на одиночный URL:
    пустая строка, текст с пробелами, путь без хоста и т.п.
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip().strip("\"'<>")
    if not text:
        return None
    if any(ch.isspace() for ch in text):
        return None
    if text.startswith("//"):
        text = "https:" + text
    elif text.startswith(("/", "\\", ".")):
        return None
    if not _SCHEME_RE.match(text):
        # Chrome/Edge часто показывают адрес без схемы: crm.local/tickets/AB-1
        text = "https://" + text
    return text


def extract_ticket(url: str, url_re: re.Pattern[str]) -> TicketLink | None:
    """Проверить URL по шаблону обращения и извлечь ID из группы (?P<id>...)."""
    match = url_re.match(url)
    if match is None:
        return None
    try:
        ticket_id = match.group("id")
    except (IndexError, KeyError):
        return None
    if not ticket_id:
        return None
    return TicketLink(id=ticket_id, url=url)


def canonical_id(ticket_id: str) -> str:
    """Ключ для сравнения ID без учёта регистра."""
    return ticket_id.strip().upper()


def extract_url_tokens(line: str) -> list[str]:
    """Вытащить URL из строки файла (например, «2026-12-24 14:35:07  https://...»)."""
    result: list[str] = []
    for token in _URL_TOKEN_RE.findall(line):
        token = token.rstrip(").,;>\"'")
        result.append(token)
    return result
