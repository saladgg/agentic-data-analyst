"""
How runs end, for operators (agent backlog RELY-3): one log line and the
metrics, wherever the end came from (the runner, a cancel, a rejection, or
a wait nobody answered).
"""

import logging

from agentic_data_analyst.agent.models import Run, RunStatus
from agentic_data_analyst.core import metrics

logger = logging.getLogger(__name__)


def record_end(run: Run) -> None:
    """Call once, when the run has reached a terminal state."""
    code = run.error_code or "none"
    logger.log(
        logging.WARNING if run.status is RunStatus.FAILED else logging.INFO,
        "Run %s ended: %s (code %s, %d lease expiries, %d tokens)",
        run.id,
        run.status.value,
        code,
        run.lease_expiries,
        run.usage.tokens,
    )
    status = {"status": run.status.value}
    metrics.agent_runs.add(1, {**status, "code": code})
    # A run cancelled before a worker took it has no duration.
    if run.clock_started_at is not None and run.finished_at is not None:
        seconds = (run.finished_at - run.clock_started_at).total_seconds()
        metrics.agent_run_duration.record(seconds, status)
