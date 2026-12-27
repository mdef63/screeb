"""Локальная тестовая CRM для проверки «Приёмника ссылок» без реального supchat.

Очередь из 1000 тестовых обращений с разными ID (24 hex). В работе всегда
одно обращение: страница показывает его, а адрес в браузере имеет вид
/main/online/<id>. Кнопки «Выполнить» и «Пропустить» фиксируют результат
текущего обращения и сразу открывают следующее — адрес меняется на
/main/online/<новый id>, и «Приёмник ссылок» ловит его автозахватом (T1).

Маршруты:
  /main/online/<id>  — открытый чат (адрес читает T1);
  /chat/<id>         — постоянная ссылка на чат;
  /finished          — очередь закончилась;
  /api/state         — состояние очереди (JSON);
  POST /api/complete — «Выполнить»: текущее обращение выполнено, открыть следующее;
  POST /api/skip     — «Пропустить»: текущее пропущено, открыть следующее;
  POST /api/reset    — новая серия из 1000 обращений с новыми ID.

Сервер использует только стандартную библиотеку Python, не делает внешних
сетевых запросов и нужен только для проверки программы. В Docker слушает
0.0.0.0 внутри контейнера; наружу порт публикуется только на 127.0.0.1.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import secrets
import sys
import threading
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

ID_LENGTH = 24
ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")
DEFAULT_PORT = 8765
DEFAULT_COUNT = 1000
DEFAULT_RETURN_AFTER = 2  # пропущенное возвращается через 2 других обращения
HISTORY_LIMIT = 30

PAGE_TEMPLATE = Path(__file__).with_name("page.html").read_text(encoding="utf-8")
INITIAL_PLACEHOLDER = "/*__INITIAL__*/null"


# --------------------------------------------------------------------- обращения
@dataclass
class Ticket:
    id: str
    number: int
    status: str = "pending"  # pending | completed | skipped
    returned: bool = False  # уже возвращалось после пропуска (второй раз не возвращаем)


def generate_ticket_id() -> str:
    """24 шестнадцатеричных символа — как ID обращения в supchat."""
    return secrets.token_hex(ID_LENGTH // 2)


class TicketFeed:
    """Очередь обращений: «Выполнить», «Пропустить», возврат пропущенных."""

    def __init__(
        self,
        count: int = DEFAULT_COUNT,
        id_factory: Callable[[], str] = generate_ticket_id,
        on_event: Callable[[str], None] | None = None,
        return_after: int = DEFAULT_RETURN_AFTER,
    ) -> None:
        if count <= 0:
            raise ValueError("count должен быть больше нуля")
        if (
            isinstance(return_after, bool)
            or not isinstance(return_after, int)
            or return_after < 0
        ):
            raise ValueError("return_after должен быть целым числом >= 0")
        self._count = int(count)
        self._id_factory = id_factory
        self._on_event = on_event
        self._return_after = return_after
        self._lock = threading.RLock()
        self._session = secrets.token_hex(4)
        self._revision = 0
        self._tickets = self._generate_tickets_locked()
        self._by_id = {ticket.id: ticket.number for ticket in self._tickets}
        self._history: list[Ticket] = []
        self._index = 1  # следующее «свежее» обращение (первое уже в работе)
        self._current: Ticket | None = self._tickets[0]
        self._pending_returns: list[tuple[int, int, Ticket]] = []
        self._return_seq = 0
        self._step = 0
        self._completed = 0
        self._skipped = 0

    # -------------------------------------------------------------- создание
    def _generate_tickets_locked(self) -> list[Ticket]:
        tickets: list[Ticket] = []
        used: set[str] = set()
        for number in range(1, self._count + 1):
            for _ in range(1000):
                ticket_id = self._id_factory()
                if ticket_id not in used:
                    used.add(ticket_id)
                    break
            else:
                raise RuntimeError("не удалось сгенерировать уникальные ID обращений")
            tickets.append(Ticket(id=ticket_id, number=number))
        return tickets

    def _emit(self, message: str) -> None:
        callback = self._on_event
        if callback is None:
            return
        try:
            callback(message)
        except Exception:
            pass

    # -------------------------------------------------------------- запросы
    @property
    def total(self) -> int:
        return self._count

    @property
    def return_after(self) -> int:
        return self._return_after

    @property
    def current(self) -> Ticket | None:
        with self._lock:
            return self._current_locked()

    def _current_locked(self) -> Ticket | None:
        ticket = self._current
        if ticket is None:
            return None
        return Ticket(
            id=ticket.id,
            number=ticket.number,
            status=ticket.status,
            returned=ticket.returned,
        )

    @property
    def finished(self) -> bool:
        with self._lock:
            return self._current is None

    def number_of(self, ticket_id: str) -> int | None:
        with self._lock:
            return self._by_id.get(ticket_id)

    def snapshot(self) -> list[Ticket]:
        """Копия всей серии (для тестов и диагностики)."""
        with self._lock:
            return [
                Ticket(
                    id=t.id,
                    number=t.number,
                    status=t.status,
                    returned=t.returned,
                )
                for t in self._tickets
            ]

    def state(self) -> dict[str, Any]:
        """Состояние для страницы и API (без всей очереди — только нужное)."""
        with self._lock:
            current = self._current_locked()
            history = [
                {"id": t.id, "number": t.number, "status": t.status}
                for t in reversed(self._history[-HISTORY_LIMIT:])
            ]
            remaining = len(self._tickets) - self._completed - self._skipped
            return {
                "session": self._session,
                "current": (
                    {"id": current.id, "number": current.number}
                    if current is not None
                    else None
                ),
                "total": len(self._tickets),
                "completed": self._completed,
                "skipped": self._skipped,
                "remaining": remaining,
                "finished": current is None,
                "return_after": self._return_after,
                "revision": self._revision,
                "history": history,
            }

    # -------------------------------------------------------------- действия
    def _advance_locked(self) -> Ticket | None:
        """Выбрать следующее обращение: возврат из отложенных или свежее."""
        next_step = self._step + 1
        due_idx = None
        due_key: tuple[int, int] | None = None
        for idx, (due, seq, _ticket) in enumerate(self._pending_returns):
            if due <= next_step:
                key = (due, seq)
                if due_key is None or key < due_key:
                    due_key, due_idx = key, idx
        if due_idx is not None:
            _due, _seq, ticket = self._pending_returns.pop(due_idx)
            self._step = next_step
            self._current = ticket
            return ticket
        if self._index < len(self._tickets):
            ticket = self._tickets[self._index]
            self._index += 1
            self._step = next_step
            self._current = ticket
            return ticket
        if self._pending_returns:
            # Свежие закончились, но есть отложенные возвраты.
            due_idx = min(
                range(len(self._pending_returns)),
                key=lambda i: (self._pending_returns[i][0], self._pending_returns[i][1]),
            )
            due, _seq, ticket = self._pending_returns.pop(due_idx)
            self._step = max(next_step, due)
            self._current = ticket
            return ticket
        self._step = next_step
        self._current = None
        return None

    def _handle(self, status: str) -> Ticket | None:
        with self._lock:
            ticket = self._current
            if ticket is None:
                return None
            old_status = ticket.status
            scheduled_return = False
            if status == "completed":
                if old_status == "pending":
                    self._completed += 1
                elif old_status == "skipped":
                    # Вернувшееся пропущенное обращение в итоге выполнено.
                    self._skipped -= 1
                    self._completed += 1
                ticket.status = "completed"
            else:
                if old_status == "pending":
                    self._skipped += 1
                ticket.status = "skipped"
                if self._return_after > 0 and not ticket.returned:
                    # Пропущенное обращение вернётся после return_after других.
                    ticket.returned = True
                    due = self._step + 1 + self._return_after
                    self._return_seq += 1
                    self._pending_returns.append((due, self._return_seq, ticket))
                    scheduled_return = True
            self._history.append(
                Ticket(
                    id=ticket.id,
                    number=ticket.number,
                    status=ticket.status,
                    returned=ticket.returned,
                )
            )
            self._revision += 1
            done = Ticket(
                id=ticket.id,
                number=ticket.number,
                status=ticket.status,
                returned=ticket.returned,
            )
            next_ticket = self._advance_locked()
            if next_ticket is not None:
                if next_ticket.status == "skipped":
                    next_info = f"возврат #{next_ticket.number}: {next_ticket.id}"
                else:
                    next_info = f"следующее #{next_ticket.number}: {next_ticket.id}"
            else:
                next_info = "очередь закончилась"
        label = "выполнено" if status == "completed" else "пропущено"
        extra = f" (вернётся через {self._return_after} др.)" if scheduled_return else ""
        self._emit(f"#{done.number} {label}: {done.id}{extra} -> {next_info}")
        return done

    def complete(self) -> Ticket | None:
        """«Выполнить»: отметить текущее выполненным и открыть следующее."""
        return self._handle("completed")

    def skip(self) -> Ticket | None:
        """«Пропустить»: отметить текущее пропущенным (вернётся) и открыть следующее."""
        return self._handle("skipped")

    def reset(self) -> None:
        """Начать заново: новая серия из count обращений с новыми ID."""
        with self._lock:
            self._tickets = self._generate_tickets_locked()
            self._by_id = {ticket.id: ticket.number for ticket in self._tickets}
            self._history.clear()
            self._pending_returns.clear()
            self._index = 1
            self._current = self._tickets[0]
            self._step = 0
            self._return_seq = 0
            self._completed = 0
            self._skipped = 0
            self._revision += 1
            first = self._tickets[0]
            total = len(self._tickets)
        self._emit(f"новая серия: {total} обращений, первое #{first.number}: {first.id}")


# --------------------------------------------------------------------- страница
def render_page(feed: TicketFeed, kind: str, ticket_id: str | None) -> str:
    """HTML страницы с вшитым начальным состоянием (kind: online|chat|finished)."""
    state = feed.state()
    state["page"] = {
        "kind": kind,
        "id": ticket_id,
        "number": feed.number_of(ticket_id) if ticket_id else None,
    }
    payload = json.dumps(state, ensure_ascii=False).replace("</", "<\\/")
    if INITIAL_PLACEHOLDER not in PAGE_TEMPLATE:
        raise RuntimeError("В page.html нет метки для начального состояния")
    return PAGE_TEMPLATE.replace(INITIAL_PLACEHOLDER, payload, 1)


def _error_page(message: str) -> str:
    return (
        "<!doctype html><html lang='ru'><meta charset='utf-8'>"
        "<title>404 — Тестовая CRM</title>"
        "<body style='font-family:Segoe UI,Arial,sans-serif;padding:32px'>"
        f"<h1>404</h1><p>{html.escape(message)}</p>"
        "<p><a href='/'>Текущее обращение</a></p></body></html>"
    )


# --------------------------------------------------------------------- HTTP
class CrmServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], feed: TicketFeed) -> None:
        super().__init__(address, CrmRequestHandler)
        self.feed = feed


class CrmRequestHandler(BaseHTTPRequestHandler):
    server: CrmServer
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Не засоряем консоль опросом /api/state каждую секунду.
        return

    # -------------------------------------------------------------- ответы
    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_html(self, status: int, text: str) -> None:
        self._send(status, text.encode("utf-8"), "text/html; charset=utf-8")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    # -------------------------------------------------------------- GET
    def do_GET(self) -> None:  # noqa: N802
        feed = self.server.feed
        path = urlsplit(self.path).path

        if path == "/":
            current = feed.current
            if current is None:
                self._redirect("/finished")
            else:
                self._redirect(f"/main/online/{current.id}")
            return
        if path == "/favicon.ico":
            self._send(204, b"", "text/plain; charset=utf-8")
            return
        if path == "/api/state":
            self._send_json(200, feed.state())
            return
        if path == "/finished":
            if feed.finished:
                self._send_html(200, render_page(feed, "finished", None))
            else:
                self._redirect("/")
            return
        if path in ("/main/online", "/main/online/"):
            # Адрес без ID: в тестовой CRM всегда ведёт к текущему обращению.
            self._redirect("/")
            return

        if path.startswith("/main/online/"):
            ticket_id = path[len("/main/online/"):]
            kind = "online"
        elif path.startswith("/chat/"):
            ticket_id = path[len("/chat/"):]
            kind = "chat"
        else:
            self._send_html(404, _error_page("Страница не найдена."))
            return

        if not ID_RE.fullmatch(ticket_id):
            self._send_html(
                404,
                _error_page(
                    "Некорректный ID обращения: нужно 24 шестнадцатеричных символа."
                ),
            )
            return
        self._send_html(200, render_page(feed, kind, ticket_id))

    # -------------------------------------------------------------- POST
    def do_POST(self) -> None:  # noqa: N802
        feed = self.server.feed
        path = urlsplit(self.path).path
        if path == "/api/complete":
            feed.complete()
            self._send_json(200, feed.state())
            return
        if path == "/api/skip":
            feed.skip()
            self._send_json(200, feed.state())
            return
        if path == "/api/reset":
            feed.reset()
            self._send_json(200, feed.state())
            return
        self._send_json(404, {"error": "not found"})


def create_server(host: str, port: int, feed: TicketFeed) -> CrmServer:
    return CrmServer((host, port), feed)


# --------------------------------------------------------------------- CLI
def _ensure_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
            except Exception:
                pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="test_crm/server.py",
        description=(
            "Локальная тестовая CRM: очередь из 1000 обращений с разными ID; "
            "кнопки «Выполнить» и «Пропустить» открывают следующее обращение."
        ),
    )
    parser.add_argument(
        "--host", default="127.0.0.1",
        help="адрес прослушивания (по умолчанию 127.0.0.1; в Docker 0.0.0.0)",
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT,
        help=f"порт (по умолчанию {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--count", type=int, default=DEFAULT_COUNT,
        help=f"сколько тестовых обращений в серии (по умолчанию {DEFAULT_COUNT})",
    )
    parser.add_argument(
        "--return-after", type=int, default=DEFAULT_RETURN_AFTER,
        help=(
            "через сколько других обращений вернуть пропущенное "
            f"(0 — не возвращать; по умолчанию {DEFAULT_RETURN_AFTER})"
        ),
    )
    parser.add_argument(
        "--open", action="store_true",
        help="открыть тестовую CRM в браузере по умолчанию",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_console()
    args = _build_parser().parse_args(argv)
    if args.count < 1:
        print("Ошибка: --count должен быть не меньше 1", file=sys.stderr)
        return 2
    if args.return_after < 0:
        print("Ошибка: --return-after должен быть не меньше 0", file=sys.stderr)
        return 2

    def on_event(message: str) -> None:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)

    feed = TicketFeed(
        count=args.count,
        on_event=on_event,
        return_after=args.return_after,
    )
    try:
        server = create_server(args.host, args.port, feed)
    except OSError as exc:
        print(
            f"Не удалось занять {args.host}:{args.port}: {exc}\n"
            "Попробуйте другой порт: --port 8766",
            file=sys.stderr,
        )
        return 1

    shown_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
    base = f"http://{shown_host}:{args.port}"
    first = feed.current
    print("Тестовая CRM запущена.", flush=True)
    print(f"  Адрес: {base}/", flush=True)
    print(f"  Очередь: {feed.total} обращений с разными ID.", flush=True)
    if first is not None:
        print(f"  Сейчас в работе #{first.number}: {base}/main/online/{first.id}", flush=True)
    print(
        "  Кнопки «Выполнить» и «Пропустить» открывают следующее обращение.",
        flush=True,
    )
    if feed.return_after > 0:
        print(
            f"  Пропущенное обращение вернётся через {feed.return_after} др. "
            "обращений (--return-after 0 — отключить возврат).",
            flush=True,
        )
    else:
        print("  Возврат пропущенных обращений отключён.", flush=True)
    print("  Остановка: Ctrl+C", flush=True)

    if args.open:
        webbrowser.open(f"{base}/")

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nОстановка тестовой CRM…", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
