"""
Daily LLM token budgets (audit FEAT-9).

Two caps, both reset at 00:00 UTC and both optional (0 = unlimited):

- per client: ``CLIENT_DAILY_TOKEN_BUDGET``, with per-client overrides in
  ``CLIENT_TOKEN_BUDGETS``;
- global: ``GLOBAL_DAILY_TOKEN_BUDGET``, a circuit breaker on total spend
  across every client.

Counters live in Redis (``INCRBY`` with a two-day expiry), so every
replica shares them. The check runs before the first LLM call of a
request (cache hits and result pages cost nothing and are never refused),
and a request's tokens are recorded afterwards, even when it failed.
A request already in flight can therefore overshoot by its own usage.

Budgets are in tokens rather than money: prices change and differ by
model, tokens don't lie. Multiply by your model's price to get a cost.

When Redis is unreachable the check follows ``RATE_LIMIT_FAIL_OPEN``,
like the rate limiter: closed (503) by default.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import redis
from redis.exceptions import RedisError

from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.errors import BudgetExceededError

logger = logging.getLogger(__name__)

KEY_PREFIX = "spend:"
KEY_TTL_SECONDS = 2 * 24 * 3600


def _now() -> datetime:
    return datetime.now(UTC)


class SpendBudget:
    def __init__(
        self,
        client: redis.Redis,
        cfg: Settings,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._redis = client
        self._cfg = cfg
        self._clock = clock

    def limit_for(self, client_id: str) -> int:
        return self._cfg.token_budget_overrides.get(
            client_id, self._cfg.client_daily_token_budget
        )

    def _keys(self, client_id: str) -> tuple[str, str]:
        day = self._clock().strftime("%Y-%m-%d")
        return (
            f"{KEY_PREFIX}{day}:client:{client_id}",
            f"{KEY_PREFIX}{day}:global",
        )

    def _seconds_to_reset(self) -> int:
        now = self._clock()
        tomorrow = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return max(int((tomorrow - now).total_seconds()), 1)

    @property
    def enabled(self) -> bool:
        return bool(
            self._cfg.client_daily_token_budget
            or self._cfg.global_daily_token_budget
            or self._cfg.client_token_budgets
        )

    def check(self, client_id: str) -> None:
        """
        Raises:
            BudgetExceededError: 429 with Retry-After until the reset.
        """
        if not self.enabled:
            return
        client_key, global_key = self._keys(client_id)
        try:
            client_used, global_used = self._redis.mget(client_key, global_key)  # type: ignore[misc]
        except RedisError:
            if not self._cfg.rate_limit_fail_open:
                raise
            logger.warning("Budget store unavailable; failing open", exc_info=True)
            return

        client_limit = self.limit_for(client_id)
        global_limit = self._cfg.global_daily_token_budget
        headers = {"Retry-After": str(self._seconds_to_reset())}
        if global_limit and int(global_used or 0) >= global_limit:
            metrics.budget_denials.add(1, {"scope": "global"})
            raise BudgetExceededError(
                "The service's daily LLM budget is used up. Try again tomorrow.",
                headers=headers,
            )
        if client_limit and int(client_used or 0) >= client_limit:
            metrics.budget_denials.add(1, {"scope": "client"})
            raise BudgetExceededError(headers=headers)

    def record(self, client_id: str, tokens: int) -> None:
        """Adds a request's tokens. Never raises: they're already spent."""
        if tokens <= 0 or not self.enabled:
            return
        client_key, global_key = self._keys(client_id)
        try:
            pipe = self._redis.pipeline()
            for key in (client_key, global_key):
                pipe.incrby(key, tokens)
                pipe.expire(key, KEY_TTL_SECONDS)
            pipe.execute()
        except RedisError:
            logger.warning("Couldn't record token spend", exc_info=True)
            metrics.budget_record_failures.add(1)
