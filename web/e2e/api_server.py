"""
The real API for the web app's browser tests, with recorded model answers
(evals/replay.toml, evals/agent_cases.toml) in place of a model. Everything
else is as shipped: the guard, the roles' checks, the runner, the reports.

    EVAL_DATABASE_URL=postgresql+psycopg2://... python web/e2e/api_server.py

Seeds the shop data into schema aibi_eval of that (throwaway!) database.
scripts/web-e2e.sh provides one.
"""

import os
import sys
import time
from pathlib import Path
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

PORT = 8787
REDIS_PORT = 8788
API_KEY = "web-e2e-key"  # noqa: S105

# What the planner does with these isn't recorded in the eval cases.
FAILS = "Plan something that can't be planned."
SLOW = "Take long enough to be cancelled."

# `make demo` (scripts/demo.sh) sets AIBI_DEMO: for people, not tests, so
# what has no recording says so instead of failing like a broken model.
DEMO = bool(os.environ.get("AIBI_DEMO"))
NOT_RECORDED = (
    "This demo replays recorded model answers and has none for this. Try the "
    'recorded examples, or run it with an OpenAI key (README, "Try it").'
)
UNRECORDED_PLAN = {
    "objective_restated": "Not one of the demo's recorded objectives.",
    "period": {"from": None, "to": None},
    "assumptions": [],
    "limitation": NOT_RECORDED,
    "questions": [],
    "steps": [],
}


def configure(database_url: str) -> None:
    """Before anything reads the settings."""
    os.environ.update(
        SKIP_DOTENV="1",
        ENV="development",
        API_KEY=API_KEY,
        DATABASE_URL=database_url,
        QUERYABLE_SCHEMA="aibi_eval",
        QUERYABLE_TABLES="customers,products,orders,order_items",
        REDIS_URL=f"redis://127.0.0.1:{REDIS_PORT}/0",
        SEMANTIC_CONTEXT_FILE=str(Path(__file__).with_name("context.toml")),
        CACHE_TTL_SECONDS="0",
        RATE_LIMIT_REQUESTS="1000",
        LLM_PROVIDER="replay",
        AGENT_ENABLED="true",
        AGENT_EXECUTION="inline",
        AGENT_DATABASE_URL=database_url,
        AGENT_MAX_ACTIVE_RUNS_PER_CLIENT="20",
    )
    if DEMO:
        # What the report credits for its text.
        for task in ("SQL", "EXPLAIN", "PLAN", "NARRATE"):
            os.environ[f"LLM_{task}_MODEL"] = "replayed answers"


def register() -> None:
    import json
    from types import SimpleNamespace

    from agentic_data_analyst.services.llm_client import (
        Completion,
        LLMUsage,
        register_provider,
    )
    from evals.agent_run import AgentReplayProvider, load_agent_cases
    from evals.run import ReplayProvider, load_cases

    unrecorded = SimpleNamespace(
        plans=[json.dumps(UNRECORDED_PLAN)], narratives=[], sql={}
    )
    explanation = (
        "This demo replays recorded model answers, and no explanation is "
        "recorded: with a model, one would be written here."
        if DEMO
        else "Recorded: what the rows show."
    )

    # The first case of an objective; later ones are its misbehaving twins.
    runs = {case.objective: case for case in reversed(load_agent_cases())}

    @register_provider("replay")
    class Replay:
        """One run at a time: the tests run in sequence."""

        name = "replay"

        def __init__(self, _cfg) -> None:
            self.run: AgentReplayProvider | None = None
            self.asks: ReplayProvider | None = None

        def complete(self, **kwargs) -> Completion:
            response_format = kwargs.get("response_format")
            task = response_format.name if response_format else None
            prompt = kwargs["prompt"]
            if task is None:
                return Completion(explanation, LLMUsage())
            if task == "analysis_plan":
                if SLOW in prompt:
                    time.sleep(4)
                planned = next((c for o, c in runs.items() if o in prompt), None)
                if planned is None and DEMO:
                    self.run = AgentReplayProvider(unrecorded)  # type: ignore[arg-type]
                    return self.run.complete(**kwargs)
                if planned is None:
                    return Completion("not a plan", LLMUsage())
                # A plan made with answers continues with the recording.
                if self.run is None or "<answers>\n" not in prompt:
                    self.run = AgentReplayProvider(planned)
            elif task == "sql_query" and "<question>" in prompt:
                # A correction continues with the recording, too.
                if self.asks is None or "<error>" not in prompt:
                    self.asks = ReplayProvider(load_cases())
                asked = self.asks.complete(**kwargs)
                if "no recorded answer" not in asked.text:
                    return asked
                if DEMO:
                    run = self.run.complete(**kwargs) if self.run else None
                    if run is not None and "no recorded answer" not in run.text:
                        return run
                    message = NOT_RECORDED.replace("'", "''")
                    sql = f"SELECT '{message}' AS demo"
                    answer = {"sql": sql, "tables_used": [], "assumptions": []}
                    return Completion(json.dumps(answer), LLMUsage())
            assert self.run is not None  # noqa: S101
            return self.run.complete(**kwargs)

        def close(self) -> None:
            pass


def main() -> None:
    database_url = os.environ["EVAL_DATABASE_URL"]
    configure(database_url)

    import uvicorn
    from agentic_data_analyst.agent import migrate
    from evals import dataset
    from fakeredis import TcpFakeServer
    from sqlalchemy import create_engine, text

    engine = create_engine(database_url)
    dataset.seed(engine, "aibi_eval")
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS agent"))
    migrate.upgrade(engine, "agent")
    engine.dispose()

    redis = TcpFakeServer(("127.0.0.1", REDIS_PORT), server_type="redis")
    Thread(target=redis.serve_forever, daemon=True).start()
    register()
    uvicorn.run("agentic_data_analyst.main:app", host="127.0.0.1", port=PORT)


if __name__ == "__main__":
    main()
