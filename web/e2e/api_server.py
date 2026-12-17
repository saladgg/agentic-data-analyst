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


def register() -> None:
    from ai_bi_analytics.services.llm_client import (
        Completion,
        LLMUsage,
        register_provider,
    )
    from evals.agent_run import AgentReplayProvider, load_agent_cases
    from evals.run import ReplayProvider, load_cases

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
                return Completion("Recorded: what the rows show.", LLMUsage())
            if task == "analysis_plan":
                if SLOW in prompt:
                    time.sleep(4)
                planned = next((c for o, c in runs.items() if o in prompt), None)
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
            assert self.run is not None  # noqa: S101
            return self.run.complete(**kwargs)

        def close(self) -> None:
            pass


def main() -> None:
    database_url = os.environ["EVAL_DATABASE_URL"]
    configure(database_url)

    import uvicorn
    from ai_bi_analytics.agent import migrate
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
    uvicorn.run("ai_bi_analytics.main:app", host="127.0.0.1", port=PORT)


if __name__ == "__main__":
    main()
