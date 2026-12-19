"""
Pagination cursors (audit FEAT-4).

A cursor is an opaque, signed token that lets a client fetch the next page
of a result without another LLM call. It carries the guard's canonical SQL
for the question, the next offset and page size, the query scope's
fingerprint and the client it was issued to, plus an expiry:

    base64url(json payload) "." base64url(HMAC-SHA256)

The signature is what makes this safe: a client can read the SQL (it is
in the response anyway) but can't change it. The SQL is still re-checked
by the guard when a page is fetched, and a cursor is refused when it
expired, belongs to another client, or the scope changed since.
"""

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

from agentic_data_analyst.core.errors import InvalidCursorError

VERSION = 1


@dataclass(frozen=True)
class Cursor:
    client_id: str
    sql: str
    offset: int
    limit: int
    scope_fingerprint: str


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class CursorSigner:
    def __init__(
        self,
        secret: bytes,
        ttl_seconds: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._secret = secret
        self._ttl = ttl_seconds
        self._clock = clock

    def _sign(self, payload: bytes) -> bytes:
        return hmac.new(self._secret, payload, hashlib.sha256).digest()

    def mint(self, cursor: Cursor) -> str:
        payload = json.dumps(
            {"v": VERSION, "exp": int(self._clock()) + self._ttl, **asdict(cursor)},
            separators=(",", ":"),
        ).encode()
        return f"{_b64(payload)}.{_b64(self._sign(payload))}"

    def parse(self, token: str, client_id: str) -> Cursor:
        """
        Raises:
            InvalidCursorError: malformed, tampered with, expired, or
                issued to another client.
        """
        try:
            payload_b64, signature_b64 = token.split(".")
            payload, signature = _unb64(payload_b64), _unb64(signature_b64)
        except ValueError as exc:
            raise InvalidCursorError() from exc
        if not hmac.compare_digest(signature, self._sign(payload)):
            raise InvalidCursorError()
        data = json.loads(payload)
        if data.get("v") != VERSION or data["exp"] < self._clock():
            raise InvalidCursorError("The cursor has expired. Ask the question again.")
        cursor = Cursor(
            client_id=data["client_id"],
            sql=data["sql"],
            offset=data["offset"],
            limit=data["limit"],
            scope_fingerprint=data["scope_fingerprint"],
        )
        if not hmac.compare_digest(cursor.client_id, client_id):
            raise InvalidCursorError()
        return cursor
