"""
Per-request id: generated (or accepted from ``X-Request-ID``), echoed in
the response header, attached to every log line, and returned in error
bodies so a client report can be matched to the server log.

Implemented as a pure ASGI middleware, outermost in the stack, so it also
catches unhandled exceptions and turns them into a generic 500 that still
carries the request id (rather than Starlette's plain-text 500).

Analysis runs execute outside any request (agent backlog RUN-5).
``bind_run`` gives them the same context: the request id becomes
``run:<run id>``, and the run and step ids reach log lines and audit rows.
"""

import json
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from opentelemetry import trace
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agentic_data_analyst.core import metrics

REQUEST_ID_HEADER = "x-request-id"
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_request_id: ContextVar[str] = ContextVar("request_id", default="-")
_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)
_step_id: ContextVar[str | None] = ContextVar("step_id", default=None)

logger = logging.getLogger(__name__)


def get_request_id() -> str:
    return _request_id.get()


def get_run_context() -> tuple[str | None, str | None]:
    """The (run id, step id) being executed, or Nones outside a run."""
    return _run_id.get(), _step_id.get()


@contextmanager
def bind_request_id(request_id: str) -> Iterator[None]:
    """For work that no HTTP request started, such as an MCP call over stdio."""
    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


@contextmanager
def bind_run(run_id: str, step_id: str | None = None) -> Iterator[None]:
    """Marks the code inside as part of a run (and step), for logs and audit."""
    tokens = (
        _request_id.set(f"run:{run_id}"),
        _run_id.set(run_id),
        _step_id.set(step_id),
    )
    try:
        yield
    finally:
        _step_id.reset(tokens[2])
        _run_id.reset(tokens[1])
        _request_id.reset(tokens[0])


def _incoming_request_id(scope: Scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == REQUEST_ID_HEADER.encode():
            candidate = value.decode("latin-1")
            # Echoed into headers and logs: accept only a safe shape.
            return candidate if _SAFE_REQUEST_ID.match(candidate) else None
    return None


def error_body(code: str, message: str) -> dict[str, str]:
    return {"detail": message, "code": code, "request_id": get_request_id()}


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope) or uuid.uuid4().hex
        token = _request_id.set(request_id)
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = list(message.get("headers", []))
                headers.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.exception("Unhandled error")
            metrics.errors.add(1, {"code": "internal_error"})
            if response_started:
                raise
            body = json.dumps(
                error_body("internal_error", "Internal server error.")
            ).encode()
            await send_with_request_id(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
        finally:
            _request_id.reset(token)


class ContextLogFilter(logging.Filter):
    """
    Adds ``request_id`` and the active OpenTelemetry ``trace_id`` /
    ``span_id`` to every record, so a log line can be joined to its trace.
    The ids are ``-`` outside a request or when tracing is disabled.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        run_id, step_id = get_run_context()
        if run_id is not None:
            # JSON logs carry them as top-level fields.
            record.run_id, record.step_id = run_id, step_id
        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            record.trace_id = format(context.trace_id, "032x")
            record.span_id = format(context.span_id, "016x")
        else:
            record.trace_id = record.span_id = "-"
        return True
