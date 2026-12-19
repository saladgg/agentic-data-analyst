"""
How values look in a report (agent backlog RPT-2). The only place that
decides: thousands separators, two decimals for measures (none for whole
numbers), one for percentages, half-even rounding.

No currency: the data doesn't say which one a column holds, so a report
doesn't either.
"""

import re
from decimal import Decimal
from typing import Any

from agentic_data_analyst.agent.models import Metric, Undefined, Unit

MISSING = "—"
MAX_LABEL = 80
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_QUARTER = re.compile(r"^(\d{4})-(Q[1-4])$")
# Numbers that name something rather than measure it.
_IDENTIFIER = re.compile(r"(^|_)(id|year|month|code|number|no)$", re.IGNORECASE)

UNDEFINED = {
    Undefined.ZERO_DENOMINATOR: "the starting value is zero",
    Undefined.NEGATIVE_DENOMINATOR: "the starting value is negative",
    Undefined.MISSING_VALUE: "a value is missing",
    Undefined.NO_VALUES: "there are no values",
}


def number(value: Decimal, places: int = 2) -> str:
    """``5190`` -> ``5,190``; ``0.0004`` -> ``0.0004``, never ``0.00``."""
    if not value:
        return "0"
    if value == value.to_integral_value():
        return f"{value:,.0f}"
    text = f"{value:,.{places}f}"
    if not text.strip("-0."):
        text = format(Decimal(f"{value:.2g}"), "f")
    return text


def metric_text(metric: Metric, *, absolute: bool = False) -> str:
    if metric.value is None:
        return "not defined"
    value = metric.value.copy_abs() if absolute else metric.value
    if metric.unit is Unit.PERCENT:
        return f"{number(value, 1)}%"
    return number(value)


def label(text: Any, limit: int = MAX_LABEL) -> str:
    """Text from the data on one line, without control characters, bounded."""
    clean = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def measure_name(column: str) -> str:
    return label(column.replace("_", " "))


def capitalised(text: str) -> str:
    return text[:1].upper() + text[1:]


def period_name(period: str) -> str:
    """``2025-07`` -> ``Jul 2025``; ``a/b`` -> ``a to b``."""
    first, _, last = period.partition("/")
    if last:
        return f"{period_name(first)} to {period_name(last)}"
    if match := _MONTH.match(first):
        return f"{_MONTHS[int(match[2]) - 1]} {match[1]}"
    if match := _QUARTER.match(first):
        return f"{match[2]} {match[1]}"
    return label(first)


def cell(value: Any, *, column: str, numeric: bool) -> str:
    """One value of a query result."""
    if value is None:
        return MISSING
    if isinstance(value, bool):
        return "yes" if value else "no"
    if numeric and not _IDENTIFIER.search(column):
        exact = Decimal(str(value))
        if exact.is_finite():
            return number(exact)
    return label(value)
