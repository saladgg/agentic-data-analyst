"""
Query execution service.

Executes validated SQL queries against the database.

Cost gate (audit FEAT-5): on Postgres, with ``MAX_QUERY_COST`` or
``MAX_QUERY_ROWS_ESTIMATE`` set, the planner's estimate
(``EXPLAIN (FORMAT JSON)``, which plans but doesn't run the query) is
checked first, and an expensive query is refused before it touches any
data. ``statement_timeout`` stays the backstop for estimates that are
wrong.
"""

import json
import logging
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.errors import QueryTooExpensiveError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CostLimits:
    """Planner-estimate caps; 0 means no cap."""

    max_cost: float = 0
    max_rows: int = 0

    @property
    def enabled(self) -> bool:
        return self.max_cost > 0 or self.max_rows > 0


def plan_estimate(db: Session, sql: str) -> tuple[float, float]:
    """(total cost, estimated rows) of the query's top plan node."""
    plan = db.execute(text(f"EXPLAIN (FORMAT JSON) {sql}")).scalar_one()
    if isinstance(plan, str):
        plan = json.loads(plan)
    top = plan[0]["Plan"]
    return float(top["Total Cost"]), float(top["Plan Rows"])


def check_cost(db: Session, sql: str, limits: CostLimits) -> None:
    cost, rows = plan_estimate(db, sql)
    over = []
    if limits.max_cost and cost > limits.max_cost:
        over.append(
            f"estimated cost {cost:,.0f} is over the limit {limits.max_cost:,.0f}"
        )
    if limits.max_rows and rows > limits.max_rows:
        over.append(
            f"estimated rows {rows:,.0f} are over the limit {limits.max_rows:,}"
        )
    if over:
        metrics.query_cost_rejections.add(1)
        logger.info(
            "Query refused by the cost gate",
            extra={"sql": sql, "cost": cost, "rows": rows},
        )
        # The message names the estimate: it is fed back to the model for
        # self-correction (FEAT-2), and tells a client why.
        raise QueryTooExpensiveError(
            "The query is estimated to be too expensive to run ("
            + "; ".join(over)
            + "). Try a narrower question."
        )


@dataclass(frozen=True)
class QueryResult:
    rows: list[dict]
    # True when the query produced more than ``max_rows`` and the extra
    # rows were dropped (audit SEC-5).
    truncated: bool = False


def _fetch(db: Session, sql: str, max_rows: int | None) -> QueryResult:
    result = db.execute(text(sql))
    if max_rows is None:
        return QueryResult([dict(row._mapping) for row in result.fetchall()])
    # Never materialise more than one row past the cap, whatever the SQL
    # says; the guard's LIMIT is the first bound, this is the second.
    rows = result.fetchmany(max_rows + 1)
    return QueryResult(
        rows=[dict(row._mapping) for row in rows[:max_rows]],
        truncated=len(rows) > max_rows,
    )


def execute_query(
    db: Session,
    sql: str,
    max_rows: int | None = None,
    cost_limits: CostLimits | None = None,
) -> QueryResult:
    """
    Executes a validated SQL query.

    On Postgres the query runs inside an explicit ``READ ONLY``
    transaction that is always rolled back, so even SQL that slipped past
    the guard cannot persist anything (audit SEC-2). This is on top of the
    connection-level ``default_transaction_read_only`` set in
    ``db/session.py``.

    Args:
        db (Session): SQLAlchemy session.
        sql (str): Safe SQL query.
        max_rows (int | None): Most rows to return; ``truncated`` is set
            when the query produced more.
        cost_limits (CostLimits | None): Planner caps (Postgres only).

    Returns:
        QueryResult: Rows as dictionaries, plus the truncation flag.
    """

    if db.get_bind().dialect.name != "postgresql":
        return _fetch(db, sql, max_rows)

    # SET TRANSACTION must be the first statement of its transaction.
    db.rollback()
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        if cost_limits is not None and cost_limits.enabled:
            check_cost(db, sql, cost_limits)
        return _fetch(db, sql, max_rows)
    finally:
        db.rollback()


class QueryExecutor:
    """``execute_query`` with the configured row cap and cost gate."""

    def __init__(
        self, max_rows: int | None, cost_limits: CostLimits | None = None
    ) -> None:
        self.max_rows = max_rows
        self.cost_limits = cost_limits

    def run(self, db: Session, sql: str, max_rows: int | None = None) -> QueryResult:
        """``max_rows`` overrides the configured cap (a page size)."""
        return execute_query(
            db,
            sql,
            max_rows=max_rows if max_rows is not None else self.max_rows,
            cost_limits=self.cost_limits,
        )
