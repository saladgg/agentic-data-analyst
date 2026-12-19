"""Waiting before another try (agent backlog RELY-1)."""

import random

MAX_BACKOFF_SECONDS = 8.0


def backoff_seconds(attempt: int, base: float) -> float:
    """
    Exponential, capped, with jitter: between half of and all of
    ``base * 2**attempt`` (``attempt`` counts from 0), so clients that
    failed together don't all come back together.
    """
    full = min(MAX_BACKOFF_SECONDS, base * 2.0**attempt)
    return full * random.uniform(0.5, 1.0)  # noqa: S311 - not a secret
