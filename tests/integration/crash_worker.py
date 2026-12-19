"""
A worker process for test_a_killed_worker_loses_no_completed_step: real
storage and queries, recorded model answers. Run as a module it executes
one run, and hangs for good when asked for the second step's SQL.
"""

import json
import os
import re
import sys
import time
from datetime import timedelta

import fakeredis
from agentic_data_analyst.agent.service import AgentServices, build_agent_services
from agentic_data_analyst.db.session import build_engine
from agentic_data_analyst.resources import Resources
from agentic_data_analyst.services.audit import build_audit_log
from agentic_data_analyst.services.llm_client import Completion, LLMClient, LLMUsage
from agentic_data_analyst.services.schema_loader import SchemaProvider
from sqlalchemy.orm import sessionmaker

from tests.fakes import plan_json
from tests.metric_helpers import make_settings

FIRST, SECOND = "How many in the north?", "Which regions are there?"
HANGING = "hanging in the second step"
LEASE = timedelta(seconds=2)
_QUESTION = re.compile(r"<question>\n(.*?)\n</question>", re.DOTALL)


class Provider:
    name = "recorded"

    def __init__(self, *, hang: bool = False) -> None:
        self.hang = hang
        self.asked: list[str] = []

    def complete(self, *, prompt, response_format=None, **_) -> Completion:
        if response_format.name == "analysis_plan":
            steps = ({"question": FIRST}, {"question": SECOND, "depends_on": ["s1"]})
            return Completion(plan_json(*steps), LLMUsage(10, 5))
        if response_format.name == "report_narrative":
            return Completion("no narrative", LLMUsage(10, 5))
        (question,) = _QUESTION.findall(prompt)
        self.asked.append(question)
        if self.hang and question == SECOND:
            print(HANGING, flush=True)
            time.sleep(600)
        sql = "SELECT region, n FROM crash_probe"
        answer = {"sql": sql, "tables_used": [], "assumptions": []}
        return Completion(json.dumps(answer), LLMUsage(10, 5))

    def close(self) -> None:
        pass


def build(provider: Provider) -> tuple[AgentServices, Resources]:
    cfg = make_settings(
        DATABASE_URL=os.environ["TEST_POSTGRES_READONLY_URL"],
        AUDIT_DATABASE_URL=os.environ["TEST_POSTGRES_AUDIT_URL"],
        AGENT_ENABLED="true",
        AGENT_DATABASE_URL=os.environ["TEST_POSTGRES_AGENT_URL"],
        QUERYABLE_TABLES="crash_probe",
    )
    engine = build_engine(cfg)
    resources = Resources(
        engine=engine,
        session_factory=sessionmaker(bind=engine),
        redis=fakeredis.FakeRedis(decode_responses=True),
        llm=LLMClient(provider, cfg),
        schema=SchemaProvider(cfg),
        audit=build_audit_log(cfg),
    )
    agent = build_agent_services(cfg, resources)
    resources.agent = agent
    # Shorter than AGENT_LEASE_SECONDS allows, so the test needn't wait.
    agent.store.lease = LEASE
    agent.worker.heartbeat_interval = LEASE.total_seconds() / 3
    return agent, resources


if __name__ == "__main__":
    services, _ = build(Provider(hang=True))
    sys.exit(0 if services.worker.run_once() else 1)
