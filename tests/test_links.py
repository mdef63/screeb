import re

import pytest

from app.links import canonical_id, extract_ticket, extract_url_tokens, normalize_url

REGEX = re.compile(
    r"^https://crm\.company\.local/tickets/(?P<id>[A-Za-z]+-\d+)(?:[/?#].*)?$"
)
URL = "https://crm.company.local/tickets/AB-12345"


def test_normalize_adds_scheme_for_displayed_url():
    assert normalize_url("crm.company.local/tickets/AB-12345") == (
        "https://crm.company.local/tickets/AB-12345"
    )


def test_normalize_keeps_scheme_and_strips_whitespace():
    assert normalize_url("  https://crm.company.local/tickets/AB-1\n") == (
        "https://crm.company.local/tickets/AB-1"
    )
    assert normalize_url('"https://crm.company.local/tickets/AB-1"') == (
        "https://crm.company.local/tickets/AB-1"
    )


def test_normalize_protocol_relative():
    assert normalize_url("//crm.company.local/tickets/AB-1") == (
        "https://crm.company.local/tickets/AB-1"
    )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "просто текст",
        "https://crm.company.local/tickets/AB-1 и еще слова",
        "/tickets/AB-12345",
        "\\\\server\\share",
        "hello world",
    ],
)
def test_normalize_rejects_non_url(raw):
    assert normalize_url(raw) is None


def test_extract_ticket_matches_and_extracts_id():
    link = extract_ticket(URL, REGEX)
    assert link is not None
    assert link.id == "AB-12345"
    assert link.url == URL


def test_extract_ticket_with_query_and_slash():
    link = extract_ticket(URL + "/?tab=comments", REGEX)
    assert link is not None and link.id == "AB-12345"


def test_extract_ticket_rejects_other_pages():
    assert extract_ticket("https://crm.company.local/tickets/", REGEX) is None
    assert extract_ticket("https://crm.company.local/settings", REGEX) is None
    assert extract_ticket("https://crm.company.local/tickets/AB-12345/extra/x", REGEX) is not None
    assert extract_ticket("https://crm.company.local/other/tickets/AB-12345", REGEX) is None


def test_canonical_id_case_insensitive():
    assert canonical_id(" ab-12345 ") == "AB-12345"


def test_extract_url_tokens_from_log_line():
    line = "2026-12-24 14:35:07  https://crm.company.local/tickets/AB-12345"
    assert extract_url_tokens(line) == ["https://crm.company.local/tickets/AB-12345"]
    assert extract_url_tokens("без ссылки") == []
