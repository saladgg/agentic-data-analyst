"""
The tools a plan's steps call (agent backlog TOOL-1 to TOOL-4, CALC-1).

Every tool is read-only (the registry refuses anything else), takes a
validated input model, and does its work only through the ``ToolContext``
the runner builds from the run row.
"""

from agentic_data_analyst.agent.tools.ask_data import AskData
from agentic_data_analyst.agent.tools.base import (
    REPLANNABLE,
    StepResult,
    Tool,
    ToolContext,
    ToolError,
    ToolErrorCode,
    ToolRegistry,
    tool_error,
)
from agentic_data_analyst.agent.tools.compute import Compute
from agentic_data_analyst.agent.tools.scope import DescribeScope


def default_registry() -> ToolRegistry:
    """The tools a planner may use."""
    return ToolRegistry([DescribeScope(), AskData(), Compute()])


__all__ = [
    "REPLANNABLE",
    "AskData",
    "Compute",
    "DescribeScope",
    "StepResult",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolErrorCode",
    "ToolRegistry",
    "default_registry",
    "tool_error",
]
