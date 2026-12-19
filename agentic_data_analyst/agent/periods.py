"""
Periods as numbers (agent backlog CALC-1, CALC-2).

Query results name periods in many ways: ``2025-07``, ``2025-07-01``, a
timestamp from ``date_trunc``, ``2025-Q3``, ``2025``. A ``PeriodAxis``
maps them onto consecutive integers at one granularity, so "the next
month" is ``+1`` and a missing month is a hole in a range, not something
to guess from strings.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import IntEnum
from typing import Any


class Grain(IntEnum):
    """Finest to coarsest."""

    DAY = 1
    WEEK = 2
    MONTH = 3
    QUARTER = 4
    YEAR = 5


_HINTS = (
    (Grain.QUARTER, ("quarter",)),
    (Grain.MONTH, ("month",)),
    (Grain.WEEK, ("week",)),
    (Grain.DAY, ("day", "daily", "date")),
    (Grain.YEAR, ("year", "annual")),
)
_QUARTER = re.compile(r"^(\d{4})-Q([1-4])$")
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")
_YEAR = re.compile(r"^\d{4}$")


def parse_period(value: Any) -> tuple[date, Grain]:
    """
    The period's first day, and how precisely it was written.

    Raises:
        ValueError: not a date, month, quarter or year.
    """
    text = str(value).strip()
    if match := _QUARTER.match(text):
        return date(int(match[1]), 3 * int(match[2]) - 2, 1), Grain.QUARTER
    if match := _MONTH.match(text):
        return date(int(match[1]), int(match[2]), 1), Grain.MONTH
    if _YEAR.match(text):
        return date(int(text), 1, 1), Grain.YEAR
    return date.fromisoformat(text[:10]), Grain.DAY


@dataclass(frozen=True)
class PeriodAxis:
    grain: Grain
    # Weeks start on whatever weekday the data's weeks do.
    week_offset: int = 0

    @classmethod
    def for_values(cls, values: Sequence[Any], hint: str | None) -> "PeriodAxis":
        """
        The granularity of a result's periods: the plan step's hint
        ("month") unless the values are written more coarsely than that.
        Without a usable hint, dates that are all the first of a month are
        months.

        Raises:
            ValueError: a value isn't a period.
        """
        parsed = [parse_period(v) for v in values]
        written = max((grain for _, grain in parsed), default=Grain.DAY)
        hinted = _hinted(hint)
        days = {day for day, _ in parsed}
        if hinted is not None and hinted >= written:
            grain = hinted
        elif written is Grain.DAY and len(days) > 1 and all(d.day == 1 for d in days):
            grain = Grain.MONTH
        else:
            grain = written
        offset = min(days).toordinal() % 7 if days and grain is Grain.WEEK else 0
        return cls(grain, offset)

    def index(self, value: Any) -> int:
        """
        Raises:
            ValueError: not a period, or coarser than this axis ("2025"
                doesn't name one month).
        """
        day, written = parse_period(value)
        if written > self.grain:
            raise ValueError(f"{value!r} doesn't name one {self.grain.name.lower()}")
        return self.index_of(day)

    def index_of(self, day: date) -> int:
        match self.grain:
            case Grain.YEAR:
                return day.year
            case Grain.QUARTER:
                return day.year * 4 + (day.month - 1) // 3
            case Grain.MONTH:
                return day.year * 12 + day.month - 1
            case Grain.WEEK:
                return (day.toordinal() - self.week_offset) // 7
            case _:
                return day.toordinal()

    def start(self, index: int) -> date:
        match self.grain:
            case Grain.YEAR:
                return date(index, 1, 1)
            case Grain.QUARTER:
                return date(index // 4, index % 4 * 3 + 1, 1)
            case Grain.MONTH:
                return date(index // 12, index % 12 + 1, 1)
            case Grain.WEEK:
                return date.fromordinal(index * 7 + self.week_offset)
            case _:
                return date.fromordinal(index)

    def label(self, index: int) -> str:
        day = self.start(index)
        match self.grain:
            case Grain.YEAR:
                return f"{day.year:04}"
            case Grain.QUARTER:
                return f"{day.year:04}-Q{index % 4 + 1}"
            case Grain.MONTH:
                return f"{day.year:04}-{day.month:02}"
            case _:
                return day.isoformat()

    def is_partial(self, index: int, as_of: date) -> bool:
        """Whether ``as_of`` falls inside the period, before its last day."""
        if as_of == date.max:
            return False
        return self.index_of(as_of) == index == self.index_of(as_of + timedelta(days=1))

    def span(self, low: int, high: int) -> str:
        """A range's label: ``2025-07/2025-12``."""
        if low == high:
            return self.label(low)
        return f"{self.label(low)}/{self.label(high)}"


def _hinted(hint: str | None) -> Grain | None:
    words = (hint or "").lower()
    for grain, names in _HINTS:
        if any(name in words for name in names):
            return grain
    return None


def listed(items: Iterable[str], limit: int = 6) -> str:
    """``a, b and 3 more``: bounded, for messages."""
    names = list(items)
    text = ", ".join(names[:limit])
    return text + (f" and {len(names) - limit} more" if len(names) > limit else "")
