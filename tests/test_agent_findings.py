"""
Findings and the validation pass (agent backlog VAL-1, VAL-2; invariants
I-6, I-9): what code concludes from metrics, and that a wrong number, a
foreign or truncated result, a gap, an old cache entry and a contradiction
are each caught.
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from agentic_data_analyst.agent.findings import MAX_METRICS_PER_FINDING, assemble
from agentic_data_analyst.agent.models import (
    Caveat,
    Denominator,
    Finding,
    FindingKind,
    Metric,
    PlanPeriod,
    Undefined,
    Unit,
)
from agentic_data_analyst.agent.tools import StepResult
from agentic_data_analyst.agent.validation import validate_findings

from tests.test_agent_compute import CHANGE, THREE, by_country, monthly, result, run
from tests.test_agent_tools import NOW

H2 = PlanPeriod(date(2025, 7, 1), date(2025, 12, 31))


def ranking(settings, rows, *, change=CHANGE, **args):
    """Every metric of: ask_data s1, compute s2, rank s3."""
    source = result(rows)
    computed = run(settings, source, **change)
    ranks = run(
        settings,
        StepResult("s2", "compute", metrics=tuple(computed)),
        step_id="s3",
        op="rank",
        **args,
    )
    return source, [*computed, *ranks]


def validate(metrics, *sources, findings=None, period=None, **overrides):
    options = {
        "period": period,
        "as_of": date(2025, 12, 31),
        "now": NOW,
        "max_evidence_age": timedelta(hours=1),
        **overrides,
    }
    found = assemble(metrics, now=NOW) if findings is None else findings
    return validate_findings(found, metrics, sources, **options)


def outcomes(validation):
    return {c.name: c.outcome for c in validation.checks if c.outcome != "ok"}


def summary(findings):
    return [(f.kind.value, f.topic, f.segment) for f in findings]


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


def test_a_finding_needs_a_metric_and_evidence():
    values = {
        "id": "f1",
        "run_id": "r",
        "client_id": "c",
        "kind": FindingKind.OBSERVATION,
        "topic": "total",
        "measure": "revenue",
        "created_at": NOW,
    }
    Finding(**values, metric_ids=("m1",), evidence_ids=("e1",))
    for missing in ("metric_ids", "evidence_ids"):
        refs = {"metric_ids": ("m1",), "evidence_ids": ("e1",), missing: ()}
        with pytest.raises(ValueError, match="at least one metric"):
            Finding(**values, **refs)


@pytest.mark.parametrize(
    "fields, problem",
    [
        ({}, "a value or a reason"),
        ({"value": Decimal(1), "undefined": Undefined.NO_VALUES}, "a value or"),
        ({"value": Decimal("NaN")}, "finite"),
        ({"value": Decimal(1), "evidence_ids": ()}, "needs evidence"),
    ],
)
def test_a_metric_is_a_finite_number_or_a_reason(fields, problem):
    values = {
        "id": "m1",
        "run_id": "r",
        "client_id": "c",
        "step_id": "s1",
        "op": "total",
        "name": "total",
        "measure": "revenue",
        "unit": Unit.MEASURE,
        "evidence_ids": ("e1",),
        "created_at": NOW,
    }
    with pytest.raises(ValueError, match=problem):
        Metric(**{**values, **fields})


# ---------------------------------------------------------------------------
# Assembly (VAL-1)
# ---------------------------------------------------------------------------


def test_the_largest_decline_is_an_anomaly_with_its_numbers(settings):
    _, metrics = ranking(settings, THREE, by="pct_change", order="asc", top=2)

    worst, second, undefined = assemble(metrics, now=NOW)

    assert (worst.id, worst.kind, worst.topic, worst.segment) == (
        "f1",
        FindingKind.ANOMALY,
        "largest_decrease",
        "Uganda",
    )
    by_id = {m.id: m for m in metrics}
    assert [(by_id[i].name, by_id[i].value) for i in worst.metric_ids] == [
        ("pct_change", -90),
        ("value", 10),
        ("value", 1),
        ("abs_change", -9),
    ]
    assert worst.evidence_ids == ("e1",) and not worst.validated
    assert "not_ranked" in {c.code for c in worst.caveats}
    assert second.kind is FindingKind.COMPARISON  # only the first is the anomaly
    # Rwanda grew from zero: no percentage.
    assert (undefined.kind, undefined.topic) == (FindingKind.LIMITATION, "undefined")
    assert undefined.segment == "Rwanda"


@pytest.mark.parametrize(
    "december, order, topic",
    [
        (20, "asc", "smallest_increase"),
        (20, "desc", "largest_increase"),
        (5, "desc", "smallest_decrease"),
    ],
)
def test_ranked_changes_are_named_for_what_they_are(settings, december, order, topic):
    _, metrics = ranking(
        settings,
        monthly(a={"07": 10, "12": december}),
        by="pct_change",
        order=order,
    )

    (finding,) = assemble(metrics, now=NOW)

    assert summary([finding]) == [("comparison", topic, "a")]


@pytest.mark.parametrize("order, topic", [("asc", "lowest"), ("desc", "highest")])
def test_ranked_values(settings, order, topic):
    metrics = run(
        settings,
        result(by_country(a=1, b=2)),
        op="rank",
        by="value",
        order=order,
        top=1,
    )

    (finding,) = assemble(metrics, now=NOW)

    assert finding.topic == topic


def test_unranked_changes_give_the_extremes(settings):
    metrics = run(settings, result(THREE), **CHANGE)

    found = assemble(metrics, now=NOW)

    assert summary(found) == [
        ("anomaly", "largest_decrease", "Uganda"),
        ("comparison", "largest_increase", "Kenya"),
        ("limitation", "undefined", "Rwanda"),
    ]


@pytest.mark.parametrize(
    "before, after, topic, headline",
    [
        (10, 20, "increase", "pct_change"),
        (10, 5, "decrease", "pct_change"),
        (10, 10, "no_change", "pct_change"),
        (0, 5, "increase", "abs_change"),  # no percentage of zero
    ],
)
def test_a_single_change(settings, before, after, topic, headline):
    metrics = run(settings, result(monthly(a={"07": before, "12": after})), **CHANGE)

    finding = assemble(metrics, now=NOW)[0]

    assert finding.topic == topic
    assert {m.id: m.name for m in metrics}[finding.metric_ids[0]] == headline


def test_other_operations(settings):
    share = run(settings, result(by_country(a=1, b=3)), op="share")
    total = run(settings, result(by_country(a=1, b=3)), op="total")
    stats = run(
        settings, result(monthly(a={"01": 1}, b={"01": None})), op="summary_stats"
    )

    assert summary(assemble(share, now=NOW)) == [("comparison", "largest_share", "b")]
    assert summary(assemble(total, now=NOW)) == [("observation", "total", None)]
    assert summary(assemble(stats, now=NOW)) == [
        ("observation", "summary", "a"),
        ("limitation", "undefined", "b"),
    ]


def test_undefined_steps_are_only_a_limitation(settings):
    for args in ({"op": "share"}, CHANGE, {"op": "total"}):
        metrics = run(settings, result([]), **args)
        (finding,) = assemble(metrics, now=NOW)
        assert finding.kind is FindingKind.LIMITATION


def test_a_findings_metrics_are_bounded(settings):
    rows = by_country(**{f"c{i}": 0 for i in range(30)})

    (finding,) = assemble(run(settings, result(rows), op="share"), now=NOW)

    assert len(finding.metric_ids) == MAX_METRICS_PER_FINDING
    assert finding.segment is None  # about several segments


def test_no_metrics_no_findings():
    assert assemble([], now=NOW) == []
    assert outcomes(validate([])) == {}


# ---------------------------------------------------------------------------
# Validation (VAL-2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change, args",
    [
        (CHANGE, {"by": "pct_change", "order": "asc"}),
        (CHANGE, {"by": "abs_change", "order": "desc"}),
        ({"op": "total"}, {"by": "value", "order": "desc"}),
        ({"op": "share"}, {"by": "value", "order": "asc"}),
        ({"op": "series_change"}, {"by": "pct_change", "order": "asc"}),
    ],
)
def test_correct_findings_validate(settings, change, args):
    source, metrics = ranking(settings, THREE, change=change, **args)

    validation = validate(metrics, source)

    assert validation.failures == []
    assert validation.findings and all(f.validated for f in validation.findings)


def test_a_ranking_of_rows_validates(settings):
    source = result(by_country(a=1, b=2, c=None))
    metrics = run(settings, source, op="rank", by="value", order="desc")

    assert validate(metrics, source).failures == []


@pytest.mark.parametrize("rows", [[], monthly(a={"07": 1})])
def test_undefined_metrics_validate_as_undefined(settings, rows):
    source = result(rows)
    for args in ({"op": "series_change"}, {"op": "total"}, {"op": "summary_stats"}):
        assert validate(run(settings, source, **args), source).failures == []


def test_ranks_that_tie_only_after_rounding_validate(settings):
    rows = by_country(a="33.33333", b="33.33334", c="33.33333")
    source, metrics = ranking(
        settings, rows, change={"op": "share"}, by="value", order="desc"
    )

    assert [m.params["rank"] for m in metrics if m.op == "rank"] == [1, 1, 1]
    assert validate(metrics, source).failures == []


def test_a_wrong_number_is_critical(settings):
    source, metrics = ranking(settings, THREE, by="pct_change", order="asc", top=1)
    wrong = [
        replace(m, value=Decimal("-89.9998")) if m.op == "rank" else m for m in metrics
    ]

    validation = validate(wrong, source)

    assert outcomes(validation)["recompute"] == "failed"
    assert validation.failures[0].details == ("f1: s3m1 doesn't match its evidence",)
    assert [f.validated for f in validation.findings] == [False, True]


def test_a_number_where_there_is_none_is_critical(settings):
    source = result(monthly(a={"07": 1, "12": None}))
    metrics = run(settings, source, **CHANGE)
    invented = [
        replace(m, undefined=None, value=Decimal(5)) if m.undefined else m
        for m in metrics
    ]

    assert outcomes(validate(invented, source))["recompute"] == "failed"


def test_a_wrong_rank_is_critical(settings):
    source, metrics = ranking(settings, THREE, by="pct_change", order="asc")
    swapped = [
        replace(m, params={**m.params, "rank": 4 - m.params["rank"]})
        if m.op == "rank"
        else m
        for m in metrics
    ]

    validation = validate(swapped, source)

    assert validation.failures[0].details == (
        "f1: s3m1 has the wrong rank",
        "f3: s3m3 has the wrong rank",
    )


@pytest.mark.parametrize(
    "denominator", [None, Denominator("", Decimal(1)), Denominator("x", Decimal(0))]
)
def test_a_percentage_needs_a_named_denominator(settings, denominator):
    source = result(by_country(a=1, b=3))
    metrics = [
        replace(m, denominator=denominator) for m in run(settings, source, op="share")
    ]

    assert outcomes(validate(metrics, source)) == {"denominator": "failed"}


def test_foreign_and_truncated_evidence_is_critical(settings):
    source = result(by_country(a=1, b=3))
    metrics = run(settings, source, op="total")
    truncated = replace(source, evidence=replace(source.evidence, truncated=True))

    foreign = validate(metrics)
    cut = validate(metrics, truncated)

    assert foreign.failures[0].details == ("f1: e1 isn't this run's",)
    # The report shows metrics no finding cites: they are checked as well.
    uncited = validate(metrics, findings=[])
    assert uncited.failures[0].details == ("e1 isn't this run's",)
    assert cut.failures[0].details == ("f1: e1 is truncated",)
    assert not foreign.findings[0].validated and not cut.findings[0].validated


def test_coverage_of_the_period_asked_about(settings):
    """The data stops in November; the metrics alone don't know that."""
    rows = monthly(
        Kenya={m: 1 for m in ("07", "08", "09", "10", "11")},
        Uganda={m: 1 for m in ("07", "08", "09", "10", "11", "12")},
    )
    source = result(rows)
    shares = run(settings, source, op="share", to_period="2025-11")
    total = run(settings, source, step_id="s3", op="total", to_period="2025-11")

    validation = validate([*shares, *total], source, period=H2)

    gap = Caveat("missing_periods", "The data has no value for Kenya in 2025-12.")
    assert outcomes(validation) == {"coverage": "caveat"}
    assert [f.caveats for f in validation.findings] == [(gap,), (gap,)]
    assert all(f.validated for f in validation.findings)


def test_coverage_only_concerns_the_findings_segment(settings):
    source, metrics = ranking(settings, THREE, by="pct_change", order="asc", top=1)

    finding = validate(metrics, source, period=H2).findings[0]

    gaps = [c.message for c in finding.caveats if c.code == "missing_periods"]
    assert len(gaps) == 1 and "Uganda" in gaps[0]  # and not repeated


def test_coverage_stops_at_as_of_and_skips_what_it_cannot_judge(settings):
    source = result(monthly(a={"07": 1, "08": 1}))
    metrics = run(settings, source, op="total")
    current = validate(metrics, source, period=H2, as_of=date(2025, 8, 31))
    future = validate(metrics, source, period=H2, as_of=date(2025, 1, 1))
    without_periods = result(by_country(a=1))
    daily = result([{"month": "2025-07-01", "revenue": 1}], hint="day")
    century = PlanPeriod(date(1925, 1, 1), date(2025, 12, 31))

    assert outcomes(current) == outcomes(future) == {}
    for source in (without_periods, daily):
        metrics = run(settings, source, op="total")
        assert outcomes(validate(metrics, source, period=century)) == {}


def test_comparisons_outside_the_period_asked_about(settings):
    rows = monthly(a={"01": 2, "02": 1})
    args = {"op": "period_change", "from_period": "2025-01", "to_period": "2025-02"}
    source = result(rows)

    validation = validate(
        run(settings, source, **args),
        source,
        period=PlanPeriod(date(2025, 2, 1), date(2025, 2, 28)),
    )

    assert outcomes(validation) == {"comparison_period": "caveat"}
    assert validation.findings[0].caveats == (
        Caveat(
            "outside_period",
            "Compares 2025-01, outside the period asked about "
            "(2025-02-01 to 2025-02-28).",
        ),
    )


@pytest.mark.parametrize(
    "source_name, age, stale",
    [("cache", 2, True), ("cache", 1, False), ("llm", 2, False)],
)
def test_old_cached_answers_are_a_caveat(settings, source_name, age, stale):
    source = result(
        by_country(a=1), source=source_name, executed_at=NOW - timedelta(hours=age)
    )

    validation = validate(run(settings, source, op="total"), source)

    assert outcomes(validation) == ({"freshness": "caveat"} if stale else {})
    if stale:
        assert validation.findings[0].caveats[0].message == (
            "Based on a cached answer from 2025-12-31 22:00 UTC."
        )


@pytest.mark.parametrize(
    "second, conflict",
    [
        (monthly(Kenya={"07": 10, "12": 5}), True),
        (monthly(Kenya={"07": 10, "12": 30}), False),
        (monthly(Uganda={"07": 10, "12": 5}), False),
    ],
)
def test_contradictions_are_a_caveat_on_both(settings, second, conflict):
    """Two queries for the same thing, with opposite answers."""
    one = result(monthly(Kenya={"07": 10, "12": 20}))
    two = result(second, step_id="s3", id="e2")
    metrics = [
        *run(settings, one, **CHANGE),
        *run(settings, two, step_id="s4", **CHANGE),
    ]

    validation = validate(metrics, one, two)

    assert outcomes(validation) == ({"contradiction": "caveat"} if conflict else {})
    flagged = [
        "validation_conflict" in {c.code for c in f.caveats}
        for f in validation.findings
    ]
    assert flagged == [conflict, conflict]
    if conflict:
        assert validation.findings[0].caveats[-1].message == (
            "Results disagree on whether revenue for Kenya rose or fell from "
            "2025-07 to 2025-12."
        )


def test_contradictions_without_segments(settings):
    one = result(
        [{"month": f"2025-{m}", "revenue": v} for m, v in (("07", 1), ("12", 2))]
    )
    two = result(
        [{"month": f"2025-{m}", "revenue": v} for m, v in (("07", 2), ("12", 1))],
        step_id="s3",
        id="e2",
    )
    metrics = [
        *run(settings, one, **CHANGE),
        *run(settings, two, step_id="s4", **CHANGE),
    ]

    caveats = validate(metrics, one, two).findings[0].caveats

    assert "whether revenue rose or fell" in caveats[-1].message


def test_check_records_are_bounded(settings):
    metrics = run(
        settings,
        result(by_country(**{f"c{i}": 1 for i in range(30)})),
        op="rank",
        by="value",
        order="asc",
    )

    check = validate(metrics).checks[0].to_json()

    assert check["check"] == "evidence" and check["outcome"] == "failed"
    assert len(check["details"]) == 10
