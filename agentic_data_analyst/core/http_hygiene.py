"""
HTTP hygiene middleware (audit FEAT-6): security headers on every
response, and a cap on request body size.

Pure ASGI middleware, so they also apply to errors raised before routing
and to the JSON 500 that ``RequestIdMiddleware`` produces.
"""

import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.request_context import error_body

# Swagger UI and ReDoc load scripts and styles from a CDN; every other
# response is JSON and needs nothing.
DOCS_PATHS = ("/docs", "/redoc")
API_CSP = "default-src 'none'; frame-ancestors 'none'"


class SecurityHeadersMiddleware:
    """
    - ``X-Content-Type-Options: nosniff``, ``X-Frame-Options: DENY`` and
      ``Referrer-Policy: no-referrer`` everywhere;
    - a deny-all Content-Security-Policy except on the interactive docs;
    - ``Cache-Control: no-store`` on API responses, which carry query
      results that shared caches must not keep;
    - ``Strict-Transport-Security`` when ``hsts_max_age`` > 0 (only enable
      it when every client reaches the API over HTTPS).
    """

    def __init__(self, app: ASGIApp, *, hsts_max_age: int = 0) -> None:
        self.app = app
        self.hsts_max_age = hsts_max_age

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        extra = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
        ]
        if not path.startswith(DOCS_PATHS):
            extra.append((b"content-security-policy", API_CSP.encode()))
        if path.startswith("/api"):
            extra.append((b"cache-control", b"no-store"))
        if self.hsts_max_age > 0:
            extra.append(
                (
                    b"strict-transport-security",
                    f"max-age={self.hsts_max_age}; includeSubDomains".encode(),
                )
            )

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [
                    (name, value) for name, value in extra if name not in present
                ]
            await send(message)

        await self.app(scope, receive, send_with_headers)


class _BodyTooLarge(BaseException):  # noqa: N818
    """
    Not an ``Exception``: FastAPI turns any Exception raised while reading
    the body into a 400, which would hide the 413.
    """


class BodySizeLimitMiddleware:
    """
    Refuses request bodies over ``max_bytes`` with 413: up front when
    ``Content-Length`` says so, otherwise as soon as the streamed body
    passes the cap (chunked requests can't sneak past it).
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", []):
            if name == b"content-length" and value.isdigit():
                if int(value) > self.max_bytes:
                    await self._refuse(send)
                    return

        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            # Only http.request messages carry a body.
            received += len(message.get("body", b""))
            if received > self.max_bytes:
                raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if started:  # pragma: no cover - the body is read before responding
                raise
            await self._refuse(send)

    async def _refuse(self, send: Send) -> None:
        metrics.errors.add(1, {"code": "request_too_large"})
        body = json.dumps(
            error_body(
                "request_too_large",
                f"The request body is over {self.max_bytes} bytes.",
            )
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
