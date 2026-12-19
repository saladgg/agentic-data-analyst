"""
The evaluation harness (audit FEAT-8): scoring, the replay provider and a
full replay run on SQLite. CI also runs it on Postgres (`make eval-replay`).
"""

import json
from datetime import date
from decimal import Decimal

import pytest
from agentic_data_analyst.services.llm_client import LLMUsage, ResponseFormat
from evals import run as runner
from evals.scoring import MAX_COLUMNS_SEARCHED, normalise, rows_match

# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, None),
        (True, True),
        (3, 3.0),
        (Decimal("1200.004"), 1200.0),
        (2.0 / 3, 0.67),
        (date(2025, 1, 5), "2025-01-05"),
        ("  Kenya ", "Kenya"),
        (b"x", "b'x'"),
    ],
)
def test_normalise(value, expected):
    assert normalise(value) == expected


@pytest.mark.parametrize(
    "expected, actual, ordered, result",
    [
        ([(1, "a")], [("a", Decimal("1.00"))], False, True),  # column order
        ([("a",), ("b",)], [("b",), ("a",)], False, True),  # row order
        ([("a",), ("b",)], [("b",), ("a",)], True, False),
        ([("Laptop",)], [(1, "Laptop", 7200)], False, True),  # extra columns
        ([("a", 1)], [("a",)], False, False),  # missing column
        ([("a",)], [("a",), ("b",)], False, False),  # extra row
        ([], [], False, True),
        ([(1.0,)], [(1.01,)], False, False),
        ([("a",)], [tuple(range(MAX_COLUMNS_SEARCHED + 1))], False, False),
    ],
)
def test_rows_match(expected, actual, ordered, result):
    assert rows_match(expected, actual, ordered=ordered) is result


# ---------------------------------------------------------------------------
# Cases and replay
# ---------------------------------------------------------------------------


def test_every_case_has_a_replay_answer():
    import tomllib

    answers = tomllib.loads(runner.REPLAY.read_text())["answers"]
    assert {c.id for c in runner.load_cases()} == set(answers)


def test_duplicate_case_ids_are_refused(tmp_path):
    path = tmp_path / "golden.toml"
    path.write_text('[[cases]]\nid = "a"\nquestion = "q"\nsql = "SELECT 1"\n' * 2)

    with pytest.raises(ValueError, match="Duplicate"):
        runner.load_cases(path)


def test_replay_answers_in_order_then_gives_up():
    case = runner.Case(id="customer_count", question="How many?", sql="SELECT 1")
    provider = runner.ReplayProvider([case])
    fmt = ResponseFormat("sql_query", {})

    def ask(prompt):
        completion = provider.complete(
            system="s", prompt=prompt, model="m", max_tokens=1, response_format=fmt
        )
        return json.loads(completion.text)["sql"]

    assert ask("<question>\nHow many?\n</question>").startswith("SELECT COUNT(id)")
    assert ask("<question>\nHow many?\n</question>") == "SELECT 'no recorded answer'"
    assert ask("no question tags") == "SELECT 'no recorded answer'"
    provider.close()


# ---------------------------------------------------------------------------
# Full runs (SQLite)
# ---------------------------------------------------------------------------


@pytest.fixture()
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'eval.db'}"


def test_replay_run_scores_every_case(db_url, tmp_path, capsys):
    report = tmp_path / "report.json"

    assert runner.main(["--database-url", db_url, "--report", str(report)]) == 0

    data = json.loads(report.read_text())
    assert data["summary"]["accuracy"] == 1.0
    assert data["summary"]["cases"] == len(runner.load_cases())
    by_id = {r["id"]: r for r in data["results"]}
    # These two only pass through self-correction.
    assert by_id["revenue_by_country"]["llm_calls"] == 2
    assert by_id["electronics_revenue"]["llm_calls"] == 2
    assert "accuracy 14/14 (100%)" in capsys.readouterr().out


def test_without_self_correction_the_run_fails(db_url, capsys):
    code = runner.main(["--database-url", db_url, "--self-correction-attempts", "0"])

    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL  revenue_by_country" in out and "database error" in out
    assert "FAIL  electronics_revenue" in out and "unsafe_sql" in out
    assert "below --min-accuracy" in out


def test_wrong_results_are_reported(db_url, monkeypatch):
    def wrong_answers(self, cases, path=runner.REPLAY):
        self._answers = {c.question: ["SELECT 42"] for c in cases}

    monkeypatch.setattr(runner.ReplayProvider, "__init__", wrong_answers)

    (result,) = runner.run(db_url, case_ids=["customer_count"])

    assert not result.passed
    assert result.reason == "wrong result: [(42,)]"


def test_without_semantic_context(db_url):
    results = runner.run(
        db_url, semantic_context=False, case_ids=["enterprise_customers"]
    )

    assert [r.passed for r in results] == [True]


def test_live_provider_comes_from_settings(db_url, monkeypatch):
    from tests.fakes import FakeProvider

    provider = FakeProvider(sql="SELECT COUNT(*) FROM customers")
    monkeypatch.setattr(runner, "build_provider", lambda cfg: provider)

    (result,) = runner.run(db_url, provider="live", case_ids=["customer_count"])

    assert result.passed
    assert (result.input_tokens, result.output_tokens) == (10, 5)
    assert provider.closed


def test_counting_provider_reports_inner_name():
    from tests.fakes import FakeProvider

    counter = runner.CountingProvider(FakeProvider())

    assert counter.name == "fake"
    assert counter.usage == LLMUsage()


def test_summary_of_nothing():
    assert runner.summarise([])["accuracy"] == 0.0


def test_database_url_is_required(monkeypatch):
    monkeypatch.delenv("EVAL_DATABASE_URL", raising=False)

    with pytest.raises(SystemExit):
        runner.main([])


# ---------------------------------------------------------------------------
# The shop's planted story (agent backlog BASE-3)
# ---------------------------------------------------------------------------

H2 = [f"2025-{m:02d}" for m in range(7, 13)]


@pytest.fixture()
def shop(db_url):
    from evals import dataset
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(db_url)
    dataset.seed(engine, None)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _revenue(*, statuses=("completed",)):
    """(country, month) → revenue, straight from the dataset constants."""
    from collections import defaultdict

    from evals import dataset

    country = {c[0]: c[2] for c in dataset.CUSTOMERS}
    price = {p[0]: p[3] for p in dataset.PRODUCTS}
    orders = {o[0]: o for o in dataset.ORDERS}
    totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for order_id, product_id, quantity in dataset.ORDER_LINES:
        _, customer_id, day, status = orders[order_id]
        if status in statuses:
            key = (country[customer_id], day.strftime("%Y-%m"))
            totals[key] += quantity * price[product_id]
    return totals


def test_shop_is_big_enough_and_keeps_the_golden_invariants():
    from evals import dataset

    assert len(dataset.ORDERS) >= 120
    assert len({o[0] for o in dataset.ORDERS}) == len(dataset.ORDERS)
    assert len({(line[0], line[1]) for line in dataset.ORDER_LINES}) == len(
        dataset.ORDER_LINES
    )
    assert 8 not in {o[1] for o in dataset.ORDERS}  # Hassan Ali never orders
    assert 10 not in {line[1] for line in dataset.ORDER_LINES}  # nor the cookbook


def test_facts_compute_the_planted_story(shop):
    from evals import facts

    known = facts.load_facts()

    ((country, jul, dec, pct),) = facts.compute(
        shop, known["largest_decline_country_h2"]
    )
    assert country == "Uganda"
    assert (jul, dec) == (pytest.approx(5190), pytest.approx(865))
    assert pct == pytest.approx(-83.33, abs=0.01)

    ((category, _, _, growth),) = facts.compute(shop, known["top_growth_category_h2"])
    assert category == "Home"
    assert growth == pytest.approx(900)

    series = {
        (c, m): r for c, m, r in facts.compute(shop, known["revenue_by_country_month"])
    }
    # The reference SQL agrees with an independent computation.
    assert series == pytest.approx({k: float(v) for k, v in _revenue().items()})
    uganda = [series[("Uganda", m)] for m in H2]
    assert uganda == sorted(uganda, reverse=True) and len(set(uganda)) == 6
    assert series[("Kenya", "2025-12")] > series[("Kenya", "2025-07")]
    # Every country every month, except the planted gap.
    missing = {
        (c, f"2025-{m:02d}")
        for c in ("Kenya", "Uganda", "Tanzania")
        for m in range(1, 13)
    } - set(series)
    assert missing == {("Tanzania", "2025-04")}


def test_decoys_would_reverse_the_story_without_the_status_filter():
    everything = _revenue(statuses=("completed", "cancelled", "pending"))

    assert everything[("Uganda", "2025-12")] > everything[("Uganda", "2025-11")]
    assert ("Tanzania", "2025-04") in everything


def test_duplicate_fact_ids_are_refused(tmp_path):
    from evals import facts

    path = tmp_path / "facts.toml"
    path.write_text('[[facts]]\nid = "a"\ndescription = "d"\nsql = "SELECT 1"\n' * 2)

    with pytest.raises(ValueError, match="Duplicate"):
        facts.load_facts(path)
