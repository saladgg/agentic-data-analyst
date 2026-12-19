"""Periods as consecutive integers (agent backlog CALC-1, CALC-2)."""

from datetime import date, datetime

import pytest
from agentic_data_analyst.agent.periods import Grain, PeriodAxis, listed, parse_period


@pytest.mark.parametrize(
    "value, day, grain",
    [
        ("2025", date(2025, 1, 1), Grain.YEAR),
        (2025, date(2025, 1, 1), Grain.YEAR),
        ("2025-Q3", date(2025, 7, 1), Grain.QUARTER),
        (" 2025-07 ", date(2025, 7, 1), Grain.MONTH),
        ("2025-07-15", date(2025, 7, 15), Grain.DAY),
        ("2025-07-01T00:00:00+00:00", date(2025, 7, 1), Grain.DAY),
        (datetime(2025, 7, 1, 5), date(2025, 7, 1), Grain.DAY),
    ],
)
def test_parse_period(value, day, grain):
    assert parse_period(value) == (day, grain)


@pytest.mark.parametrize("value", ["July", "2025-13", "2025-Q5", "", None, "0000"])
def test_parse_period_rejects(value):
    with pytest.raises(ValueError):
        parse_period(value)


@pytest.mark.parametrize(
    "values, hint, grain",
    [
        (["2025-07-01", "2025-08-01"], "month", Grain.MONTH),
        (["2025-07-01", "2025-10-01"], "calendar quarter", Grain.QUARTER),
        (["2025-07-07"], "week", Grain.WEEK),
        (["2025-07-07"], "daily", Grain.DAY),
        (["2025-01-01"], "year", Grain.YEAR),
        # The values are coarser than the hint: the values win.
        (["2025-07", "2025-08"], "day", Grain.MONTH),
        # No usable hint: firsts of months are months, unless there's only one.
        (["2025-07-01", "2025-08-01"], None, Grain.MONTH),
        (["2025-07-01"], "period", Grain.DAY),
        (["2025-07-01", "2025-07-02"], None, Grain.DAY),
        (["2025-Q1"], None, Grain.QUARTER),
        ([], None, Grain.DAY),
        ([], "week", Grain.WEEK),
    ],
)
def test_the_grain_comes_from_the_hint_and_the_values(values, hint, grain):
    assert PeriodAxis.for_values(values, hint).grain is grain


@pytest.mark.parametrize(
    "axis, value, label, following",
    [
        (PeriodAxis(Grain.YEAR), "2025-07-15", "2025", "2026"),
        (PeriodAxis(Grain.QUARTER), "2025-12", "2025-Q4", "2026-Q1"),
        (PeriodAxis(Grain.MONTH), "2025-12-31", "2025-12", "2026-01"),
        (PeriodAxis(Grain.DAY), "2024-02-28", "2024-02-28", "2024-02-29"),
    ],
)
def test_the_next_period_is_plus_one(axis, value, label, following):
    index = axis.index(value)

    assert axis.label(index) == label
    assert axis.label(index + 1) == following
    assert axis.index(axis.label(index)) == index  # labels round-trip


def test_weeks_start_where_the_datas_weeks_do():
    axis = PeriodAxis.for_values(["2025-07-13", "2025-07-06"], "week")  # Sundays

    assert axis.index("2025-07-13") == axis.index("2025-07-06") + 1
    assert axis.label(axis.index("2025-07-09")) == "2025-07-06"


def test_a_coarser_period_does_not_name_one():
    with pytest.raises(ValueError, match="'2025' doesn't name one month"):
        PeriodAxis(Grain.MONTH).index("2025")


def test_partial_periods():
    axis = PeriodAxis(Grain.MONTH)
    december = axis.index("2025-12")

    assert axis.is_partial(december, date(2025, 12, 15))
    assert not axis.is_partial(december, date(2025, 12, 31))  # complete
    assert not axis.is_partial(december, date(2026, 1, 15))
    assert not axis.is_partial(axis.index("9999-12"), date.max)
    assert not PeriodAxis(Grain.DAY).is_partial(
        date(2025, 1, 1).toordinal(), date(2025, 1, 1)
    )


def test_span_and_listed():
    axis = PeriodAxis(Grain.MONTH)
    low = axis.index("2025-07")

    assert axis.span(low, low) == "2025-07"
    assert axis.span(low, low + 5) == "2025-07/2025-12"
    assert listed(["a", "b"]) == "a, b"
    assert listed("abcdefgh", limit=3) == "a, b, c and 5 more"
