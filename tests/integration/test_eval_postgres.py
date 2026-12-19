"""
The evaluation harness and semantic context on a real PostgreSQL (audit
FEAT-3, FEAT-8). Skipped unless TEST_POSTGRES_OWNER_URL is set (it seeds
its own schema, so it needs a writable role).
"""

import os

import pytest
from agentic_data_analyst.db.session import build_engine
from agentic_data_analyst.services.schema_loader import load_query_scope
from evals import run as runner
from sqlalchemy.orm import Session

OWNER_URL = os.getenv("TEST_POSTGRES_OWNER_URL")
SCHEMA = "aibi_eval_test"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="TEST_POSTGRES_OWNER_URL not set"),
]


def test_replay_run_passes_on_postgres():
    results = runner.run(OWNER_URL, schema=SCHEMA)  # type: ignore[arg-type]

    assert [r.id for r in results if not r.passed] == []


def test_scope_carries_comments_foreign_keys_and_values():
    runner.run(OWNER_URL, schema=SCHEMA, case_ids=["customer_count"])  # type: ignore[arg-type]
    cfg = runner.eval_settings(
        OWNER_URL,  # type: ignore[arg-type]
        SCHEMA,
        self_correction_attempts=1,
        semantic_context=True,
    )
    engine = build_engine(cfg)
    try:
        with Session(engine) as session:
            scope = load_query_scope(session, cfg)
    finally:
        engine.dispose()

    assert scope.table_comments["orders"] == "One row per checkout."
    assert scope.column_comments["orders"]["status"].startswith("Only completed")
    assert scope.column_values["orders"]["status"] == (
        "cancelled",
        "completed",
        "pending",
    )
    assert "customer_id references customers.id" in scope.foreign_keys["orders"]
    assert (
        "  -- status: Only completed orders count towards sales and revenue; "
        "values: 'cancelled', 'completed', 'pending'\n"
    ) in scope.description


def test_facts_run_on_postgres():
    from evals import facts

    runner.run(OWNER_URL, schema=SCHEMA, case_ids=["customer_count"])  # type: ignore[arg-type]
    cfg = runner.eval_settings(
        OWNER_URL,  # type: ignore[arg-type]
        SCHEMA,
        self_correction_attempts=1,
        semantic_context=True,
    )
    engine = build_engine(cfg)
    known = facts.load_facts()
    try:
        with Session(engine) as session:
            decline = facts.compute(session, known["largest_decline_country_h2"])
            growth = facts.compute(session, known["top_growth_category_h2"])
            series = facts.compute(session, known["revenue_by_country_month"])
    finally:
        engine.dispose()

    assert decline[0][0] == "Uganda"
    assert growth[0][0] == "Home"
    # The month key is ISO on Postgres too (default DateStyle).
    assert ("Uganda", "2025-12") in {(c, m) for c, m, _ in series}
    assert ("Tanzania", "2025-04") not in {(c, m) for c, m, _ in series}
