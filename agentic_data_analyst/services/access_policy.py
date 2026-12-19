"""
Per-client scoping (audit FEAT-7).

``ACCESS_POLICY_FILE`` (TOML) narrows what each API client can query,
within the global scope (QUERYABLE_TABLES, REDACTED_COLUMNS)::

    # Clients not listed below get this; without [default] they get the
    # whole global scope.
    [default]
    tables = ["products"]

    [clients.reporting - svc]
    tables = ["orders", "order_items", "products", "customers"]
    redacted_columns = ["customers.email"]

    [clients.reporting - svc.row_filters]
    orders = "region = 'EU'"
    customers = "region = 'EU'"

- ``tables``: the tables and views the client may use (absent: all).
- ``redacted_columns``: hidden on top of REDACTED_COLUMNS
  (``table.column`` or a bare column name).
- ``row_filters``: a condition per table. Every reference to the table in
  the executed SQL becomes a subquery with that WHERE clause, so the
  client only ever reads matching rows. The condition may use columns the
  client can't see (e.g. a tenant id).

Each client's scope is the global one, narrowed: the model is only shown
what the client may query, and the guard enforces the same thing. A
client's scope has its own fingerprint, so response cache entries and
pagination cursors are never shared across different access. Sampled
column values are dropped for row-filtered tables (they were read across
all rows).

The database is still the authoritative layer: for hard tenant isolation,
mirror row filters with Postgres row-level security.
"""

import re
import threading
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from agentic_data_analyst.core.security import CLIENT_ID_PATTERN
from agentic_data_analyst.services.schema_loader import QueryScope
from agentic_data_analyst.services.sql_validator import DIALECT, validate_sql

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_POLICY_KEYS = {"tables", "redacted_columns", "row_filters"}
_FORBIDDEN_IN_FILTERS = (exp.Query, exp.Subquery, exp.Table, exp.AggFunc, exp.Window)


class AccessPolicyError(ValueError):
    """The access policy file is malformed."""


def canonical_row_filter(table: str, condition: str) -> str:
    """
    Validates a row filter and returns its canonical SQL. It must be a
    plain condition on the table's own columns: no subqueries, tables,
    aggregates or window functions, and nothing the SQL guard forbids.
    """
    try:
        parsed = sqlglot.condition(condition, dialect=DIALECT)
    except SqlglotError as exc:
        raise AccessPolicyError(f"Row filter for {table} can't be parsed") from exc
    if isinstance(parsed, exp.Query) or any(parsed.find_all(*_FORBIDDEN_IN_FILTERS)):
        raise AccessPolicyError(
            f"Row filter for {table} must be a plain condition on its columns"
        )
    canonical = parsed.sql(dialect=DIALECT, comments=False)
    probe = exp.select("1").from_(exp.to_table(table)).where(parsed)
    try:
        validate_sql(probe.sql(dialect=DIALECT))
    except ValueError as exc:
        raise AccessPolicyError(f"Row filter for {table} is rejected: {exc}") from exc
    return canonical


@dataclass(frozen=True)
class ClientPolicy:
    # Lower-cased; None means every table in the global scope.
    tables: frozenset[str] | None = None
    redacted_columns: tuple[str, ...] = ()
    # Lower-cased table -> canonical condition.
    row_filters: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, label: str, data: object) -> "ClientPolicy":
        if not isinstance(data, dict) or set(data) - _POLICY_KEYS:
            raise AccessPolicyError(f"{label}: only {sorted(_POLICY_KEYS)} are allowed")
        tables = data.get("tables")
        if tables is not None and (
            not isinstance(tables, list)
            or not all(isinstance(t, str) and _IDENTIFIER.match(t) for t in tables)
        ):
            raise AccessPolicyError(f"{label}: tables must be a list of table names")
        redacted = data.get("redacted_columns", [])
        if not isinstance(redacted, list) or not all(
            isinstance(entry, str)
            and entry.count(".") <= 1
            and all(_IDENTIFIER.match(part) for part in entry.split("."))
            for entry in redacted
        ):
            raise AccessPolicyError(
                f"{label}: redacted_columns entries must be 'table.column' or 'column'"
            )
        filters = data.get("row_filters", {})
        if not isinstance(filters, dict) or not all(
            isinstance(t, str) and _IDENTIFIER.match(t) and isinstance(c, str)
            for t, c in filters.items()
        ):
            raise AccessPolicyError(
                f"{label}: row_filters must map table names to conditions"
            )
        return cls(
            tables=frozenset(t.lower() for t in tables) if tables is not None else None,
            redacted_columns=tuple(r.lower() for r in redacted),
            row_filters={
                t.lower(): canonical_row_filter(t, c) for t, c in filters.items()
            },
        )

    def narrow(self, scope: QueryScope) -> QueryScope:
        """The client's view of the global scope."""
        keep = [
            t for t in scope.columns if self.tables is None or t.lower() in self.tables
        ]
        hidden_everywhere = {c for c in self.redacted_columns if "." not in c}
        hidden_by_table: dict[str, set[str]] = {}
        for entry in self.redacted_columns:
            if "." in entry:
                t, c = entry.split(".")
                hidden_by_table.setdefault(t, set()).add(c)

        def hidden(table: str) -> set[str]:
            return hidden_by_table.get(table.lower(), set()) | hidden_everywhere

        columns: dict[str, list[tuple[str, str]]] = {}
        redacted: dict[str, frozenset[str]] = {}
        for t in keep:
            visible = [
                (c, ty) for c, ty in scope.columns[t] if c.lower() not in hidden(t)
            ]
            columns[t] = visible
            removed = {c.lower() for c, _ in scope.columns[t]} - {
                c.lower() for c, _ in visible
            }
            if removed or t in scope.redacted:
                redacted[t] = frozenset(removed | set(scope.redacted.get(t, ())))

        row_filters = {
            t: self.row_filters[t.lower()]
            for t in keep
            if t.lower() in self.row_filters
        }
        kept = set(keep)

        def fk_visible(table: str, note: str) -> bool:
            local, _, target = note.partition(" references ")
            target_table, _, target_col = target.partition(".")
            return (
                target_table in kept
                and local.lower() not in hidden(table)
                and target_col.lower() not in hidden(target_table)
            )

        return replace(
            scope,
            columns=columns,
            redacted=redacted,
            row_filters=row_filters,
            table_comments={t: c for t, c in scope.table_comments.items() if t in kept},
            column_comments={
                t: {c: n for c, n in notes.items() if c.lower() not in hidden(t)}
                for t, notes in scope.column_comments.items()
                if t in kept
            },
            column_values={
                t: {c: v for c, v in values.items() if c.lower() not in hidden(t)}
                for t, values in scope.column_values.items()
                # Sampled across all rows: would leak filtered-out values.
                if t in kept and t not in row_filters
            },
            foreign_keys={
                t: notes
                for t, fks in scope.foreign_keys.items()
                if t in kept and (notes := tuple(n for n in fks if fk_visible(t, n)))
            },
        )


class AccessPolicy:
    def __init__(
        self,
        clients: dict[str, ClientPolicy],
        default: ClientPolicy | None = None,
    ) -> None:
        self.clients = clients
        self.default = default
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], QueryScope] = {}

    def policy_for(self, client_id: str) -> ClientPolicy | None:
        return self.clients.get(client_id, self.default)

    def scope_for(self, client_id: str, scope: QueryScope) -> QueryScope:
        policy = self.policy_for(client_id)
        if policy is None:
            return scope
        key = (client_id, scope.fingerprint)
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        narrowed = policy.narrow(scope)
        with self._lock:
            # The global scope changes rarely (once per TTL at most); drop
            # entries for older ones.
            self._cache = {
                k: v for k, v in self._cache.items() if k[1] == scope.fingerprint
            }
            self._cache[key] = narrowed
        return narrowed

    @classmethod
    def load(cls, path: Path | None) -> "AccessPolicy | None":
        if path is None:
            return None
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise AccessPolicyError(
                f"Can't read ACCESS_POLICY_FILE {path}: {exc}"
            ) from exc
        return cls.from_mapping(data)

    @classmethod
    def from_mapping(cls, data: dict[str, object]) -> "AccessPolicy":
        unknown = set(data) - {"default", "clients"}
        if unknown:
            raise AccessPolicyError(f"Unknown sections: {sorted(unknown)}")
        clients_data = data.get("clients", {})
        if not isinstance(clients_data, dict):
            raise AccessPolicyError("[clients] must be a table of client ids")
        clients = {}
        for client_id, policy in clients_data.items():
            if not CLIENT_ID_PATTERN.match(client_id):
                raise AccessPolicyError(f"Invalid client id {client_id!r}")
            clients[client_id] = ClientPolicy.from_mapping(
                f"clients.{client_id}", policy
            )
        default = (
            ClientPolicy.from_mapping("default", data["default"])
            if "default" in data
            else None
        )
        return cls(clients, default)
