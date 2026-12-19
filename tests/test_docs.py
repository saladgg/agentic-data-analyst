"""The documentation's claims that code can check."""

import re
from pathlib import Path

from agentic_data_analyst.agent.models import TRANSITIONS, RunStatus

ROOT = Path(__file__).resolve().parents[1]
ENDS = {RunStatus.FAILED, RunStatus.CANCELLED}


def _state_diagram() -> str:
    text = (ROOT / "docs" / "architecture.md").read_text()
    (diagram,) = re.findall(r"```mermaid\nstateDiagram-v2\n(.*?)```", text, re.S)
    return diagram


def test_the_run_state_diagram_matches_the_transition_table():
    drawn = {
        (RunStatus(a), RunStatus(b))
        for a, b in re.findall(r"^\s*(\w+) --> (\w+)", _state_diagram(), re.M)
    }
    allowed = {
        (a, b) for a, targets in TRANSITIONS.items() for b in targets if b not in ENDS
    }
    assert drawn == allowed


def test_every_unfinished_state_can_fail_or_be_cancelled():
    # The diagram says so in words rather than drawing every arrow.
    for state, targets in TRANSITIONS.items():
        assert targets >= ENDS or not targets, state
