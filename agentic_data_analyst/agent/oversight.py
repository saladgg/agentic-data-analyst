"""
Ends the waits nobody answered (agent backlog HITL-1, HITL-2).

The worker does this on every poll, and the API before it accepts a run, an
answer or a decision, so it also happens where no worker runs
(``AGENT_EXECUTION=inline``).
"""

from agentic_data_analyst.agent.outcome import record_end
from agentic_data_analyst.agent.store import RunStore
from agentic_data_analyst.core import metrics


def expire_waits(store: RunStore) -> int:
    """Cancels the runs that waited too long; returns how many."""
    expired = store.expire_waits()
    for run, kind in expired:
        record_end(run)
        metrics.agent_oversight.add(
            1, {"kind": kind.value if kind else "clarification", "outcome": "expired"}
        )
    return len(expired)
