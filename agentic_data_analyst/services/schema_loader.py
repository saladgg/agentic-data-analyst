"""
Schema introspection service.

Builds the *query scope*: the tables and columns the LLM is shown and the
SQL guard lets a query read (audit SEC-7). Both use the same object, so
the model can't be told about something it isn't allowed to query, or
the other way round.

Introspection costs several catalog queries, so ``SchemaProvider`` keeps
the scope in process for ``SCHEMA_CACHE_TTL_SECONDS`` (audit PERF-1).
Cache hits on the response cache then cost no database round trip at all.

The scope is deliberately *not* shared through Redis: it is the SQL
guard's table allowlist, and the guard must not trust anything a Redis
client could write. One introspection per process per TTL is cheap.

Semantic context (audit FEAT-3): the description shown to the model also
carries table and column comments (``COMMENT ON``), foreign keys between
in-scope tables, and the values of low-cardinality text columns
(``SCHEMA_SAMPLE_VALUES``). Redacted columns contribute nothing.
"""

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property

from sqlalchemy import Connection, Engine, String, column, inspect, select, table
from sqlalchemy.engine.interfaces import ReflectedColumn
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueryScope:
    schema: str
    # table -> visible (name, type) columns, in database order
    columns: dict[str, list[tuple[str, str]]]
    # table -> lower-cased column names hidden from the LLM and the guard
    redacted: dict[str, frozenset[str]] = field(default_factory=dict)
    # Semantic context, all optional (audit FEAT-3).
    table_comments: dict[str, str] = field(default_factory=dict)
    # table -> column -> comment
    column_comments: dict[str, dict[str, str]] = field(default_factory=dict)
    # table -> column -> every distinct value (low-cardinality text only)
    column_values: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    # table -> "col references other_table.col" notes
    foreign_keys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # table -> SQL condition applied to every read (per-client, FEAT-7)
    row_filters: dict[str, str] = field(default_factory=dict)

    @property
    def tables(self) -> frozenset[str]:
        return frozenset(self.columns)

    @cached_property
    def description(self) -> str:
        """
        Schema text for the LLM prompt (visible columns only): one
        ``table(col TYPE, ...)`` line per table, followed by ``--`` notes
        for its comment, column comments and values, and foreign keys.
        """
        return "".join(
            f"{name}({', '.join(f'{c} {t}' for c, t in cols)})\n"
            + "".join(f"  -- {note}\n" for note in self._notes(name))
            for name, cols in self.columns.items()
        )

    def _notes(self, table_name: str) -> list[str]:
        notes = []
        if comment := self.table_comments.get(table_name):
            notes.append(comment)
        comments = self.column_comments.get(table_name, {})
        values = self.column_values.get(table_name, {})
        for col, _type in self.columns[table_name]:
            parts = []
            if col in comments:
                parts.append(comments[col])
            if col in values:
                parts.append("values: " + ", ".join(_quote(v) for v in values[col]))
            if parts:
                notes.append(f"{col}: " + "; ".join(p.rstrip(". ") for p in parts))
        notes.extend(self.foreign_keys.get(table_name, ()))
        return notes

    @cached_property
    def fingerprint(self) -> str:
        """
        Changes whenever anything the model sees or the guard enforces
        changes; part of the response cache key.
        """
        material = json.dumps(
            {
                "schema": self.schema,
                "columns": self.columns,
                "redacted": {t: sorted(c) for t, c in sorted(self.redacted.items())},
                "table_comments": self.table_comments,
                "column_comments": self.column_comments,
                "column_values": self.column_values,
                "foreign_keys": self.foreign_keys,
                "row_filters": self.row_filters,
            },
            sort_keys=True,
        )
        return hashlib.sha256(material.encode()).hexdigest()[:32]


# Longest value, and longest comment, shown to the model.
MAX_VALUE_LENGTH = 60
MAX_COMMENT_LENGTH = 300


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _one_line(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _table_comment(inspector, name: str, schema: str | None) -> str | None:
    try:
        comment = inspector.get_table_comment(name, schema=schema).get("text")
    except NotImplementedError:  # SQLite has no comments
        return None
    return _one_line(comment, MAX_COMMENT_LENGTH) if comment else None


def _foreign_keys(
    inspector,
    name: str,
    schema: str | None,
    in_scope: set[str],
    hidden_for: Callable[[str], set[str]],
) -> tuple[str, ...]:
    """Foreign keys between in-scope tables whose columns are all visible."""
    notes = []
    for fk in inspector.get_foreign_keys(name, schema=schema):
        target = fk["referred_table"]
        local, remote = fk["constrained_columns"], fk["referred_columns"]
        if target not in in_scope or (fk.get("referred_schema") or schema) != schema:
            continue
        if {c.lower() for c in local} & hidden_for(name) or {
            c.lower() for c in remote
        } & hidden_for(target):
            continue
        for src, dst in zip(local, remote, strict=True):
            notes.append(f"{src} references {target}.{dst}")
    return tuple(notes)


def _sample_values(
    bind: Engine | Connection,
    name: str,
    schema: str | None,
    cols: list[ReflectedColumn],
    limit: int,
) -> dict[str, tuple[str, ...]]:
    """
    The distinct values of each text column that has at most ``limit`` of
    them (and none longer than MAX_VALUE_LENGTH). Runs on its own
    short-lived connection, read-only with the statement timeout like every
    app connection; a column that can't be sampled (timeout, column
    privilege) is skipped.
    """
    found: dict[str, tuple[str, ...]] = {}
    text_cols = [c["name"] for c in cols if isinstance(c["type"], String)]
    if not text_cols or limit <= 0:
        return found

    def sample(conn: Connection) -> None:
        for col in text_cols:
            query = (
                select(column(col))
                .select_from(table(name, schema=schema))
                .where(column(col).is_not(None))
                .distinct()
                .limit(limit + 1)
            )
            try:
                values = [str(v) for v in conn.execute(query).scalars()]
            except SQLAlchemyError:
                logger.info("Can't sample values of %s.%s", name, col, exc_info=True)
                if isinstance(bind, Engine):
                    conn.rollback()
                continue
            if 0 < len(values) <= limit and all(
                len(v) <= MAX_VALUE_LENGTH for v in values
            ):
                found[col] = tuple(sorted(values))

    if isinstance(bind, Engine):
        with bind.connect() as conn:
            sample(conn)
    else:  # a session bound to a connection (tests)
        sample(bind)
    return found


def _parse_redactions(entries: list[str]) -> tuple[dict[str, set[str]], set[str]]:
    per_table: dict[str, set[str]] = {}
    everywhere: set[str] = set()
    for entry in entries:
        if "." in entry:
            table, column = entry.lower().split(".")
            per_table.setdefault(table, set()).add(column)
        else:
            everywhere.add(entry.lower())
    return per_table, everywhere


def load_query_scope(db: Session, cfg: Settings) -> QueryScope:
    """
    Introspects the queryable schema (tables and views), applies
    ``QUERYABLE_TABLES`` and ``REDACTED_COLUMNS``.
    """
    bind = db.get_bind()
    inspector = inspect(bind)
    # SQLite (tests) has no schemas; Postgres uses the configured one.
    schema = cfg.queryable_schema if bind.dialect.name == "postgresql" else None

    names = sorted(
        set(inspector.get_table_names(schema=schema))
        | set(inspector.get_view_names(schema=schema))
    )

    if cfg.queryable_tables:
        wanted = {t.lower() for t in cfg.queryable_tables}
        missing = wanted - {n.lower() for n in names}
        if missing:
            logger.warning(
                "QUERYABLE_TABLES entries not found in schema %s: %s",
                cfg.queryable_schema,
                sorted(missing),
            )
        names = [n for n in names if n.lower() in wanted]

    redact_by_table, redact_everywhere = _parse_redactions(cfg.redacted_columns)

    def hidden_for(table_name: str) -> set[str]:
        return redact_by_table.get(table_name.lower(), set()) | redact_everywhere

    columns: dict[str, list[tuple[str, str]]] = {}
    redacted: dict[str, frozenset[str]] = {}
    table_comments: dict[str, str] = {}
    column_comments: dict[str, dict[str, str]] = {}
    column_values: dict[str, dict[str, tuple[str, ...]]] = {}
    foreign_keys: dict[str, tuple[str, ...]] = {}
    for name in names:
        hidden = hidden_for(name)
        visible_cols = []
        removed: set[str] = set()
        for col in inspector.get_columns(name, schema=schema):
            if col["name"].lower() in hidden:
                removed.add(col["name"].lower())
            else:
                visible_cols.append(col)
        columns[name] = [(c["name"], str(c["type"])) for c in visible_cols]
        if removed:
            redacted[name] = frozenset(removed)

        if comment := _table_comment(inspector, name, schema):
            table_comments[name] = comment
        if notes := {
            c["name"]: _one_line(c.get("comment") or "", MAX_COMMENT_LENGTH)
            for c in visible_cols
            if c.get("comment")
        }:
            column_comments[name] = notes
        if fks := _foreign_keys(inspector, name, schema, set(names), hidden_for):
            foreign_keys[name] = fks
        if values := _sample_values(
            bind, name, schema, visible_cols, cfg.schema_sample_values
        ):
            column_values[name] = values

    return QueryScope(
        schema=cfg.queryable_schema,
        columns=columns,
        redacted=redacted,
        table_comments=table_comments,
        column_comments=column_comments,
        column_values=column_values,
        foreign_keys=foreign_keys,
    )


class SchemaProvider:
    """
    The current query scope, introspected at most once per TTL per process.
    A TTL of 0 introspects on every call.
    """

    def __init__(
        self, cfg: Settings, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._cfg = cfg
        self._clock = clock
        self._lock = threading.Lock()
        self._scope: QueryScope | None = None
        self._expires_at = 0.0

    def get(self, db: Session) -> QueryScope:
        ttl = self._cfg.schema_cache_ttl_seconds
        with self._lock:
            if self._scope is not None and self._clock() < self._expires_at:
                metrics.schema_cache_lookups.add(1, {"result": "hit"})
                return self._scope
        metrics.schema_cache_lookups.add(1, {"result": "miss"})
        # Introspect outside the lock: concurrent misses may both
        # introspect, but no request waits on another's catalog queries.
        scope = load_query_scope(db, self._cfg)
        if ttl > 0:
            with self._lock:
                self._scope = scope
                self._expires_at = self._clock() + ttl
        return scope

    def invalidate(self) -> None:
        with self._lock:
            self._scope = None
