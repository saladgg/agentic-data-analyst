"""
The result contract an ``ask_data`` step checks (agent backlog TOOL-4).

A plan step says what shape of answer it needs: which column is the
``period`` (dates or months), which is the ``segment`` (a text dimension)
and which is the ``measure`` (a number). Later steps (Phase 3's exact
metrics) compute on those roles, so a result that doesn't have them is
caught here, deterministically, before it becomes evidence.

Columns are matched to roles by type, preferring a column whose name
matches the step's hint ("revenue", "country"). When that can't decide,
the problem goes back to the model in plain words, and the step asks once
more.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

ROLES = ("period", "measure", "segment")

NUMBER, TEXT, DATE, BOOLEAN, NULL = "number", "text", "date", "boolean", "null"

# Months ("2025-07"), days, ISO timestamps, years and quarters.
_PERIOD_TEXT = re.compile(
    r"^\d{4}(-(0[1-9]|1[0-2])(-\d{2}([T ][\d:.+\-Z]+)?)?|-Q[1-4])?$"
)


class Expects(BaseModel):
    """
    The column roles a step needs. Each value is a hint: the period's
    granularity, or what the segment and the measure are.
    """

    model_config = ConfigDict(extra="forbid")

    period: str | None = Field(default=None, max_length=64, description='e.g. "month"')
    segment: str | None = Field(
        default=None, max_length=64, description='e.g. "country"'
    )
    measure: str | None = Field(
        default=None, max_length=64, description='e.g. "revenue"'
    )

    def expected(self) -> dict[str, str]:
        return {
            role: hint for role in ROLES if (hint := getattr(self, role)) is not None
        }


@dataclass(frozen=True)
class ContractCheck:
    """Result columns per role, or why the result doesn't fit."""

    roles: dict[str, str] = field(default_factory=dict)
    problem: str | None = None


def value_type(value: Any) -> str:
    if value is None:
        return NULL
    if isinstance(value, bool):
        return BOOLEAN
    if isinstance(value, int | float | Decimal):
        return NUMBER
    if isinstance(value, date | datetime):
        return DATE
    return TEXT


def column_types(rows: Sequence[dict[str, Any]]) -> dict[str, str]:
    """
    One type per column, over its non-null values: a column mixing types
    is ``text``, an all-null one ``null``. Columns come from the first row
    (every row has the same keys).
    """
    if not rows:
        return {}
    types: dict[str, str] = {}
    for name in rows[0]:
        seen = {value_type(row.get(name)) for row in rows} - {NULL}
        types[name] = seen.pop() if len(seen) == 1 else (NULL if not seen else TEXT)
    return types


def _is_period(values: Iterable[Any], hint: str) -> bool:
    found = False
    for value in values:
        if value is None:
            continue
        found = True
        if isinstance(value, date | datetime):
            continue
        if isinstance(value, str) and _PERIOD_TEXT.match(value.strip()):
            continue
        is_year = isinstance(value, int) and not isinstance(value, bool)
        if is_year and "year" in hint.lower() and 1000 <= value <= 9999:
            continue
        return False
    return found


def _matches(name: str, hint: str) -> bool:
    name, hint = name.lower(), hint.lower()
    return hint in name or name in hint


def check_contract(
    rows: Sequence[dict[str, Any]], *, truncated: bool, expects: Expects
) -> ContractCheck:
    """
    Maps result columns to the expected roles.

    A result with no rows fits any contract: "nothing matched" is an
    answer. A truncated one never does: totals over part of the data are
    wrong, so the question has to aggregate further.
    """
    expected = expects.expected()
    if not expected or not rows:
        return ContractCheck()
    if truncated:
        return ContractCheck(
            problem=(
                f"the result was cut off after {len(rows)} rows, so totals "
                "over it would be wrong; aggregate so the whole answer fits"
            )
        )

    types = column_types(rows)
    roles: dict[str, str] = {}
    for role in ROLES:
        if role not in expected:
            continue
        hint = expected[role]
        free = [c for c in types if c not in roles.values()]
        if role == "period":
            candidates = [c for c in free if _is_period((r[c] for r in rows), hint)]
        elif role == "measure":
            candidates = [c for c in free if types[c] == NUMBER]
        else:
            candidates = [c for c in free if types[c] == TEXT]
        named = [c for c in candidates if _matches(c, hint)]
        pick = named if len(named) == 1 else candidates
        if len(pick) == 1:
            roles[role] = pick[0]
            continue
        if not candidates:
            return ContractCheck(problem=_missing(role, hint))
        return ContractCheck(
            problem=(
                f"several columns could be the {role} ({', '.join(candidates)}); "
                f"return one, named for the {hint}"
            )
        )

    keys = [roles[r] for r in ("period", "segment") if r in roles]
    if keys:
        seen: set[tuple[Any, ...]] = set()
        for row in rows:
            key = tuple(row[k] for k in keys)
            if key in seen:
                return ContractCheck(
                    problem=(
                        f"more than one row per ({', '.join(keys)}); aggregate "
                        "to one row each"
                    )
                )
            seen.add(key)
    elif len(rows) > 1:
        measure = expected["measure"]
        return ContractCheck(
            problem=f"expected a single {measure} value, got {len(rows)} rows"
        )
    return ContractCheck(roles=roles)


def _missing(role: str, hint: str) -> str:
    kind = {
        "period": "dates, months (YYYY-MM) or years",
        "measure": "numbers",
        "segment": "text",
    }[role]
    return f"no {role} column: expected a column of {kind} for the {hint}"
