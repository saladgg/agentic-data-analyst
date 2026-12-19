"""
What a run's tokens went on, and what they cost (agent backlog RELY-5).

The cost is an estimate: tokens as the provider reports them, times the
prices in ``LLM_PRICES``. It is worked out when the tokens are spent, so a
later price change doesn't rewrite old runs. A model without a price has no
cost, and then neither does the run: a total that leaves something out
would look like a low one.
"""

from decimal import Decimal
from enum import StrEnum

from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.services.llm_client import LLMUsage

MILLION = Decimal(1_000_000)


class Task(StrEnum):
    PLAN = "plan"
    SQL = "sql"
    NARRATE = "narrate"


def model_for(cfg: Settings, task: Task) -> str:
    return {
        Task.PLAN: cfg.llm_plan_model,
        Task.SQL: cfg.llm_sql_model,
        Task.NARRATE: cfg.llm_narrate_model,
    }[task]


def cost_usd(cfg: Settings, task: Task, usage: LLMUsage) -> Decimal | None:
    """None when ``LLM_PRICES`` doesn't have the task's model."""
    price = cfg.llm_prices.get(model_for(cfg, task))
    if price is None:
        return None
    return (
        usage.input_tokens * price.input + usage.output_tokens * price.output
    ) / MILLION
