"""
The compute tool (agent backlog CALC-1, CALC-2): each operation's numbers,
its typed undefineds, what it refuses, and a randomised comparison with
the validation pass's independent implementation.
"""

import random
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest
from agentic_data_analyst.agent.models import Caveat, Column, Metric, Undefined, Unit
from agentic_data_analyst.agent.tools import StepResult, ToolError, ToolErrorCode
from agentic_data_analyst.agent.tools import compute as module
from agentic_data_analyst.agent.tools.compute import Compute, ComputeInput
from agentic_data_analyst.agent.validation import Reference, _agrees
from pydantic import ValidationError

from tests.test_agent_tools import NOW, FakePipeline, evidence, make_ctx


def result(rows, *, hint="month", step_id="s1", **overrides) -> StepResult:
    """A completed ask_data step: rows of (month, country, revenue) subsets."""
    names = {"month": "period", "country": "segment", "revenue": "measure"}
    roles = {names[c]: c for c in rows[0]} if rows else {}
    columns = tuple(
        Column(c, "number" if c == "revenue" else "text") for c in (rows or [{}])[0]
    )
    values = {"roles": roles, "columns": columns, **overrides}
    return StepResult(
        step_id, "ask_data", evidence(rows, step_id=step_id, **values), hint
    )


def monthly(**countries) -> list[dict[str, Any]]:
    """``Kenya={"07": 1}`` → one row per country and 2025 month."""
    return [
        {"month": f"2025-{month}", "country": country, "revenue": value}
        for country, months in countries.items()
        for month, value in months.items()
    ]


def by_country(**countries) -> list[dict[str, Any]]:
    return [{"country": c, "revenue": v} for c, v in countries.items()]


def run(settings, source, *, step_id="s2", follow_up=False, as_of=None, **args):
    overrides: dict[str, Any] = {"as_of": as_of} if as_of else {}
    ctx = make_ctx(
        settings,
        FakePipeline(),
        step_id=step_id,
        load_step={source.step_id: source}.__getitem__,
        may_follow_up=follow_up,
        **overrides,
    )
    output = Compute().run(ComputeInput(input=source.step_id, **args), ctx)
    assert output.metric_ids == [m.id for m in ctx.metrics]
    assert output.undefined == sum(m.value is None for m in ctx.metrics)
    return ctx.metrics


def ranked(settings, rows, change, **args):
    """The metrics of a rank over a compute step over ``rows``."""
    metrics = run(settings, result(rows), **change)
    source = StepResult("s2", "compute", metrics=tuple(metrics))
    return run(settings, source, step_id="s3", op="rank", **args)


def values(metrics) -> list[tuple]:
    return [
        (m.name, m.segment, m.undefined if m.value is None else str(m.value))
        for m in metrics
    ]


def codes(metric: Metric) -> list[str]:
    return [c.code for c in metric.caveats]


def fails(code: ToolErrorCode, match: str):
    class _Fails:
        def __enter__(self):
            self.raises = pytest.raises(ToolError, match=match)
            self.caught = self.raises.__enter__()

        def __exit__(self, *exc):
            done = self.raises.__exit__(*exc)
            assert self.caught.value.code is code
            return done

    return _Fails()


H2 = {"from_period": "2025-07", "to_period": "2025-12"}
CHANGE = {"op": "period_change", **H2}

# ---------------------------------------------------------------------------
# total and share
# ---------------------------------------------------------------------------


def test_total_per_segment_and_overall(settings):
    rows = monthly(Kenya={"07": "0.10", "08": "0.20"}, Uganda={"07": 1, "08": -2.5})

    metrics = run(settings, result(rows), op="total")

    assert values(metrics) == [
        ("total", "Kenya", "0.30"),  # exact, unlike floats
        ("total", "Uganda", "-1.5"),
        ("total", None, "-1.20"),
    ]
    first = metrics[0]
    assert (first.id, first.step_id, first.op) == ("s2m1", "s2", "total")
    assert (first.unit, first.measure, first.period) == (
        Unit.MEASURE,
        "revenue",
        "2025-07/2025-08",
    )
    assert first.evidence_ids == ("e1",) and first.created_at == NOW
    assert first.params == {"input": "s1"} and first.caveats == ()


def test_total_of_a_single_value(settings):
    (metric,) = run(settings, result([{"revenue": 7}]), op="total")

    assert (metric.value, metric.segment, metric.period) == (Decimal(7), None, None)


@pytest.mark.parametrize(
    "bounds, total, period",
    [
        ({"from_period": "2025-08"}, "6", "2025-08/2025-09"),
        ({"to_period": "2025-08-31"}, "3", "2025-07/2025-08"),
        ({"from_period": "2025-08", "to_period": "2025-08"}, "2", "2025-08"),
    ],
)
def test_total_over_a_range(settings, bounds, total, period):
    rows = monthly(Kenya={"07": 1, "08": 2, "09": 4})

    metrics = run(settings, result(rows), op="total", **bounds)

    assert (str(metrics[-1].value), metrics[-1].period) == (total, period)


def test_missing_periods_are_gaps_not_interpolated(settings):
    rows = monthly(Kenya={"01": 1, "02": 1, "03": 1}, Tanzania={"01": 1, "03": None})

    kenya, tanzania, overall = run(settings, result(rows), op="total")

    gap = Caveat(
        "missing_periods", "The data has no value for Tanzania in 2025-02, 2025-03."
    )
    assert kenya.caveats == ()
    assert tanzania.caveats == overall.caveats == (gap,)
    assert tanzania.value == 1


def test_a_gap_outside_the_data_is_reported_for_a_requested_range(settings):
    rows = [{"month": "2025-07", "revenue": 1}]

    (metric,) = run(settings, result(rows), op="total", **H2)

    assert metric.caveats[0].message == (
        "The data has no value in 2025-08, 2025-09, 2025-10, 2025-11, 2025-12."
    )


def test_totals_of_nothing_are_undefined_not_zero(settings):
    (empty,) = run(settings, result([]), op="total")
    (null,) = run(settings, result([{"revenue": None}]), op="total")
    (nan,) = run(settings, result([{"revenue": "NaN"}]), op="total")

    assert empty.undefined is null.undefined is nan.undefined is Undefined.NO_VALUES
    assert codes(null) == codes(nan) == ["missing_values"]


def test_share_names_its_denominator(settings):
    rows = by_country(Kenya=1, Uganda=1, Tanzania=1)

    metrics = run(settings, result(rows), op="share")

    assert [str(m.value) for m in metrics] == ["33.3333"] * 3
    assert metrics[0].unit is Unit.PERCENT
    assert metrics[0].denominator.value == 3
    assert metrics[0].denominator.label == "revenue of all 3 segments returned"


@pytest.mark.parametrize(
    "rows, expected, caveats",
    [
        (by_country(a=0, b=0), [Undefined.ZERO_DENOMINATOR] * 2, []),
        (by_country(a=1, b=-1), [Undefined.ZERO_DENOMINATOR] * 2, ["negative_values"]),
        (
            by_country(a=1, b=-3),
            [Undefined.NEGATIVE_DENOMINATOR] * 2,
            ["negative_values"],
        ),
        (by_country(a=6, b=-2), [Decimal(150), Decimal(-50)], ["negative_values"]),
        (
            by_country(a=4, b=None),
            [Decimal(100), Undefined.NO_VALUES],
            ["missing_values"],
        ),
        ([], [Undefined.NO_VALUES], []),
    ],
)
def test_share_edge_cases(settings, rows, expected, caveats):
    metrics = run(settings, result(rows), op="share")

    assert [m.value if m.undefined is None else m.undefined for m in metrics] == (
        expected
    )
    assert codes(metrics[0]) == caveats


def test_a_null_segment_is_a_segment(settings):
    rows = [{"country": None, "revenue": 1}, {"country": "Kenya", "revenue": 3}]

    metrics = run(settings, result(rows), op="share")

    assert values(metrics) == [
        ("share", "(none)", "25.0000"),
        ("share", "Kenya", "75.0000"),
    ]


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------


def test_period_change(settings):
    rows = monthly(Uganda={"07": "5190.00", "12": "865.00"})

    metrics = run(settings, result(rows), **CHANGE)

    assert values(metrics) == [
        ("value", "Uganda", "5190.00"),
        ("value", "Uganda", "865.00"),
        ("abs_change", "Uganda", "-4325.00"),
        ("pct_change", "Uganda", "-83.3333"),
    ]
    change = metrics[3]
    assert (change.comparison_period, change.period) == ("2025-07", "2025-12")
    assert change.denominator.label == "revenue in 2025-07"
    assert str(change.denominator.value) == "5190.00"
    assert codes(change) == ["missing_periods"]  # August to November


@pytest.mark.parametrize(
    "before, after, change, relative",
    [
        (0, 5, Decimal(5), Undefined.ZERO_DENOMINATOR),
        (-10, 5, Decimal(15), Undefined.NEGATIVE_DENOMINATOR),
        (10, -5, Decimal(-15), Decimal(-150)),
        (10, 10, Decimal(0), Decimal(0)),
        (None, 5, Undefined.MISSING_VALUE, Undefined.MISSING_VALUE),
        (5, None, Undefined.MISSING_VALUE, Undefined.MISSING_VALUE),
    ],
)
def test_period_change_edge_cases(settings, before, after, change, relative):
    rows = [
        {"month": "2025-07", "revenue": before},
        {"month": "2025-12", "revenue": after},
    ]

    metrics = run(settings, result(rows), **CHANGE)

    got = [m.value if m.undefined is None else m.undefined for m in metrics[2:]]
    assert got == [change, relative]


def test_a_period_still_running_is_a_caveat(settings):
    from datetime import date

    rows = monthly(Kenya={"11": 10, "12": 4})
    args = {"op": "period_change", "from_period": "2025-11", "to_period": "2025-12"}

    partial = run(settings, result(rows), as_of=date(2025, 12, 15), **args)
    complete = run(settings, result(rows), as_of=date(2025, 12, 31), **args)

    assert partial[-1].caveats == (
        Caveat("partial_period", "2025-12 isn't complete as of 2025-12-15."),
    )
    assert complete[-1].caveats == ()


def test_series_change_leaves_gaps_undefined(settings):
    rows = monthly(Tanzania={"03": 10, "05": 20, "06": 25})

    metrics = run(settings, result(rows), op="series_change")

    changes = [m for m in metrics if m.name == "pct_change"]
    assert [(m.comparison_period, m.period) for m in changes] == [
        ("2025-03", "2025-04"),
        ("2025-04", "2025-05"),
        ("2025-05", "2025-06"),
    ]
    assert [m.undefined for m in changes] == [
        Undefined.MISSING_VALUE,
        Undefined.MISSING_VALUE,
        None,
    ]
    assert changes[2].value == 25
    assert codes(changes[0]) == ["missing_periods"]


@pytest.mark.parametrize("rows", [[], [{"month": "2025-07", "revenue": 1}]])
def test_a_series_needs_two_periods(settings, rows):
    (metric,) = run(settings, result(rows), op="series_change")

    assert metric.undefined is Undefined.NO_VALUES
    assert codes(metric) == ["single_period"]


# ---------------------------------------------------------------------------
# rank
# ---------------------------------------------------------------------------

THREE = monthly(
    Kenya={"07": 10, "12": 20},
    Uganda={"07": 10, "12": 1},
    Tanzania={"07": 10, "12": 5},
    Rwanda={"07": 0, "12": 5},
)


def test_rank_changes(settings):
    worst, second = ranked(settings, THREE, CHANGE, by="pct_change", order="asc", top=2)

    assert (worst.segment, worst.value) == ("Uganda", Decimal(-90))
    assert (second.segment, second.params["rank"]) == ("Tanzania", 2)
    assert worst.id == "s3m1" and worst.op == "rank" and worst.name == "pct_change"
    assert worst.params["ranked"] == 3
    assert worst.source_metric_id == "s2m8"  # Uganda's pct_change
    assert worst.denominator.value == 10
    assert (worst.comparison_period, worst.period) == ("2025-07", "2025-12")
    # Rwanda grew from zero: no percentage, and the ranking says so.
    assert worst.caveats[-1] == Caveat("not_ranked", "Without a value to rank: Rwanda.")


def test_rank_totals_leaves_out_the_overall_total(settings):
    metrics = ranked(settings, THREE, {"op": "total"}, by="value", order="desc")

    assert [m.segment for m in metrics] == ["Kenya", "Tanzania", "Uganda", "Rwanda"]


def test_rank_a_single_series(settings):
    rows = [{"month": f"2025-0{m}", "revenue": v} for m, v in ((1, 4), (2, 8), (3, 2))]

    (metric,) = ranked(
        settings, rows, {"op": "series_change"}, by="abs_change", order="asc", top=1
    )

    assert (metric.value, metric.period, metric.segment) == (-6, "2025-03", None)


def test_ties_share_a_rank_and_are_kept(settings):
    rows = by_country(a=3, b=5, c=5, d=1)

    metrics = run(settings, result(rows), op="rank", by="value", order="desc", top=1)

    assert [(m.segment, m.params["rank"]) for m in metrics] == [("b", 1), ("c", 1)]
    assert metrics[0].caveats == (Caveat("tie", "2 are tied at rank 1."),)
    everyone = run(settings, result(rows), op="rank", by="value", order="desc")
    assert [m.params["rank"] for m in everyone] == [1, 1, 3, 4]
    assert everyone[2].caveats == ()


def test_ranking_nothing_is_undefined(settings):
    (rows,) = run(settings, result([]), op="rank", by="value", order="asc")
    (changes,) = ranked(
        settings,
        monthly(a={"07": 0, "12": 1}),
        CHANGE,
        by="pct_change",
        order="asc",
    )
    (series,) = ranked(
        settings, [], {"op": "series_change"}, by="pct_change", order="asc"
    )

    assert rows.undefined is changes.undefined is series.undefined
    assert rows.undefined is Undefined.NO_VALUES
    assert rows.caveats[-1].message == "Without a value to rank: the total."


# ---------------------------------------------------------------------------
# summary_stats
# ---------------------------------------------------------------------------


def test_summary_stats(settings):
    rows = monthly(a={"01": 1, "02": 2, "03": 4}, b={"01": 1, "02": 2, "03": None})

    metrics = run(settings, result(rows), op="summary_stats")

    assert values(metrics)[:5] == [
        ("count", "a", "3"),
        ("min", "a", "1"),
        ("max", "a", "4"),
        ("mean", "a", "2.333333"),
        ("median", "a", "2"),
    ]
    assert values(metrics)[5:] == [
        ("count", "b", "2"),
        ("min", "b", "1"),
        ("max", "b", "2"),
        ("mean", "b", "1.500000"),
        ("median", "b", "1.5"),
    ]
    assert metrics[0].unit is Unit.COUNT and metrics[1].unit is Unit.MEASURE


def test_summary_stats_across_segments_and_of_nothing(settings):
    across = run(settings, result(by_country(a=1, b=3)), op="summary_stats")
    nothing = run(settings, result([]), op="summary_stats")

    assert [(m.segment, m.value) for m in across][:2] == [(None, 2), (None, 1)]
    assert nothing[0].value == 0
    assert {m.undefined for m in nothing[1:]} == {Undefined.NO_VALUES}


# ---------------------------------------------------------------------------
# Refusals (CALC-2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        {"op": "total"},
        {"op": "share"},
        CHANGE,
        {"op": "series_change"},
        {"op": "summary_stats"},
        {"op": "rank", "by": "value", "order": "asc"},
    ],
)
def test_truncated_evidence_is_refused(settings, args):
    source = result(THREE, truncated=True)

    with fails(ToolErrorCode.TRUNCATED_INPUT, "aggregate in SQL"):
        run(settings, source, **args)
    assert ToolError(ToolErrorCode.TRUNCATED_INPUT, "").replannable


@pytest.mark.parametrize(
    "source, args, problem",
    [
        (result([{"revenue": 1}]), {"op": "share"}, "has no segment column"),
        (
            result([{"revenue": 1}]),
            {"op": "total", "from_period": "2025"},
            "no periods to choose from",
        ),
        (
            result([*THREE, THREE[0]]),
            {"op": "total"},
            "more than one row per segment and period",
        ),
        (
            # Two days of one month, for a monthly question.
            result([{"month": d, "revenue": 1} for d in ("2025-07-01", "2025-07-02")]),
            {"op": "total"},
            "more than one row",
        ),
        (
            result([{"month": "0000", "revenue": 1}]),
            {"op": "total"},
            "s1's month column",
        ),
        (
            result(THREE),
            {"op": "period_change", "from_period": "2024", "to_period": "2025"},
            "'2024' doesn't name one month",
        ),
        (
            result(THREE),
            {
                "op": "period_change",
                "from_period": "2025-07-01",
                "to_period": "2025-07-31",
            },
            "Both periods are 2025-07",
        ),
        (
            result(
                [{"month": m, "revenue": 1} for m in ("2025-07-01", "9999-12-31")],
                hint="day",
            ),
            {"op": "total"},
            "spans more than 1000 days",
        ),
        (
            result(THREE),
            {"op": "rank", "by": "value", "order": "asc"},
            "several periods per segment",
        ),
        (
            result(by_country(a=1)),
            {"op": "rank", "by": "pct_change", "order": "asc"},
            "no changes to rank",
        ),
        (StepResult("s1", "describe_scope"), {"op": "total"}, "has no numbers"),
    ],
)
def test_unusable_inputs_are_refused(settings, source, args, problem):
    with fails(ToolErrorCode.INVALID_INPUT, problem):
        run(settings, source, **args)


def test_metrics_can_only_be_ranked_by_what_they_have(settings):
    totals = StepResult(
        "s2", "compute", metrics=tuple(run(settings, result(THREE), op="total"))
    )

    with fails(ToolErrorCode.INVALID_INPUT, "needs a query result"):
        run(settings, totals, op="share")
    with fails(ToolErrorCode.INVALID_INPUT, "can't be ranked by pct_change"):
        run(settings, totals, op="rank", by="pct_change", order="asc")


def test_the_number_of_metrics_is_bounded(settings, monkeypatch):
    monkeypatch.setattr(module, "MAX_METRICS", 10)

    with fails(ToolErrorCode.INVALID_INPUT, "more than 10 metrics"):
        run(settings, result(THREE), **CHANGE)


def test_rows_without_a_period_are_left_out_and_said_so(settings):
    rows = [{"month": None, "revenue": 5}, {"month": "2025-07", "revenue": 1}]

    (metric,) = run(settings, result(rows), op="total")

    assert metric.value == 1
    assert metric.caveats == (
        Caveat("rows_without_period", "1 rows without a month were left out."),
    )


def test_a_missing_requested_period_is_asked_for_once(settings):
    rows = monthly(Kenya={"07": 1, "11": 2})

    with fails(ToolErrorCode.INSUFFICIENT_EVIDENCE, "s1 has no data for 2025-12"):
        run(settings, result(rows), follow_up=True, **CHANGE)
    with fails(ToolErrorCode.INSUFFICIENT_EVIDENCE, "for the start to 2024-01"):
        run(settings, result(rows), follow_up=True, op="total", to_period="2024-01")
    with fails(ToolErrorCode.INSUFFICIENT_EVIDENCE, "for 2026-01 to the end"):
        run(settings, result(rows), follow_up=True, op="total", from_period="2026-01")

    # Asked already: the metrics say what is missing instead.
    metrics = run(settings, result(rows), **CHANGE)
    assert metrics[-1].undefined is Undefined.MISSING_VALUE
    late = run(settings, result(rows), op="total", from_period="2026-01")
    assert late[-1].undefined is Undefined.NO_VALUES
    assert late[-1].period == "2026-01"
    early = run(settings, result(rows), op="total", to_period="2024-01")
    assert early[-1].period == "2024-01"


def test_period_change_of_an_empty_result(settings):
    with fails(ToolErrorCode.INSUFFICIENT_EVIDENCE, "2025-07 to 2025-12"):
        run(settings, result([]), follow_up=True, **CHANGE)

    metrics = run(settings, result([]), **CHANGE)

    assert [(m.name, m.undefined) for m in metrics] == [
        ("abs_change", Undefined.NO_VALUES),
        ("pct_change", Undefined.NO_VALUES),
    ]


@pytest.mark.parametrize(
    "args, problem",
    [
        ({"op": "forecast"}, "Input should be"),
        ({"op": "total", "by": "value"}, "by doesn't apply to total"),
        ({"op": "rank", "order": "asc"}, "rank needs by and order"),
        ({"op": "period_change", "from_period": "2025-07"}, "needs from_period and"),
        ({"op": "total", "from_period": "July"}, "'July' isn't a period"),
        (
            {"op": "total", "from_period": "2025-12", "to_period": "2025-07"},
            "must not be after",
        ),
        ({"op": "rank", "by": "value", "order": "asc", "top": 21}, "less than"),
        ({"op": "total", "formula": "1+1"}, "Extra inputs"),
    ],
)
def test_input_validation(args, problem):
    with pytest.raises(ValidationError, match=problem):
        ComputeInput(input="s1", **args)


# ---------------------------------------------------------------------------
# Against the reference implementation (agent/validation.py)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_every_operation_agrees_with_the_reference(settings, seed):
    rng = random.Random(seed)  # noqa: S311
    rows = [
        {
            "month": f"2025-{month:02}",
            "country": country,
            "revenue": rng.choice(
                [None, 0, str(Decimal(rng.randint(-500, 99_999)) / 100), rng.random()]
            ),
        }
        for country in "abc"
        for month in range(1, 13)
        if rng.random() < 0.8
    ]
    source = result(rows)
    reference = Reference(source)
    span = {"from_period": "2025-02", "to_period": "2025-11"}

    for args in (
        {"op": "total"},
        {"op": "total", **span},
        {"op": "share", **span},
        {"op": "period_change", **span},
        {"op": "series_change"},
        {"op": "summary_stats", **span},
    ):
        for metric in run(settings, source, **args):
            assert _agrees(metric, reference.value(metric)), (args, metric)


def test_rounding_is_half_even_and_once():
    assert module.percent(Decimal("0.00012345"), Decimal(1)) == Decimal("0.0123")
    assert module.percent(Decimal("0.0000005"), Decimal(1)) == Decimal("0.0000")
    assert module.percent(Decimal("0.0000015"), Decimal(1)) == Decimal("0.0002")


def test_sums_stay_exact_at_any_scale(settings):
    rows = by_country(a="1e300", b="1e-300")

    metrics = run(settings, result(rows), op="total")

    assert Fraction(metrics[-1].value) == Fraction(10) ** 300 + Fraction(1, 10**300)
