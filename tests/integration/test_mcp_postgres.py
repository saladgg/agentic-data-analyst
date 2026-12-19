"""
The MCP server on a real PostgreSQL, with the three roles (agent backlog
MCP-2, Phase 7's exit): an MCP client investigates the milestone question
over HTTP, through the same controls and into the same audit log, and a
real stdio process acts as its key's client only.

Skipped unless TEST_POSTGRES_* are set (see test_agent_postgres.py).
"""

import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import anyio
import fakeredis
import httpx2
import pytest
from agentic_data_analyst.agent import migrate
from agentic_data_analyst.agent.service import build_agent_services
from agentic_data_analyst.agent.store import NewRun
from agentic_data_analyst.core.security import hash_api_key
from agentic_data_analyst.db.session import build_engine
from agentic_data_analyst.main import create_app
from agentic_data_analyst.resources import Resources
from agentic_data_analyst.services.audit import build_audit_log
from agentic_data_analyst.services.llm_client import LLMClient
from agentic_data_analyst.services.schema_loader import SchemaProvider
from evals import dataset
from evals.agent_run import AgentReplayProvider, load_agent_cases
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult, TextContent
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.metric_helpers import make_settings

OWNER_URL = os.getenv("TEST_POSTGRES_OWNER_URL")
AGENT_URL = os.getenv("TEST_POSTGRES_AGENT_URL")
READONLY_URL = os.getenv("TEST_POSTGRES_READONLY_URL")
AUDIT_URL = os.getenv("TEST_POSTGRES_AUDIT_URL")
SHOP = "aibi_mcp"
KEYS = {"acme": "acme-" + "k" * 40, "globex": "globex-" + "k" * 40}

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (OWNER_URL and AGENT_URL and READONLY_URL and AUDIT_URL),
        reason="TEST_POSTGRES_{OWNER,AGENT,READONLY,AUDIT}_URL not set",
    ),
]

MILESTONE = next(c for c in load_agent_cases() if c.id == "milestone_largest_decline")
(QUESTION,) = MILESTONE.sql  # the run's one data question, as recorded


@pytest.fixture(scope="module")
def owner():
    engine = create_engine(OWNER_URL)  # type: ignore[arg-type]
    dataset.seed(engine, SHOP)
    with engine.begin() as conn:
        conn.execute(text(f"GRANT USAGE ON SCHEMA {SHOP} TO ai_bi_readonly"))
        conn.execute(
            text(f"GRANT SELECT ON ALL TABLES IN SCHEMA {SHOP} TO ai_bi_readonly")
        )
    migrate.upgrade(engine, "agent")
    yield engine
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA {SHOP} CASCADE"))
    engine.dispose()


def environment(**extra: str) -> dict[str, str]:
    """The settings of the API and of the stdio process, as variables."""
    return {
        "DATABASE_URL": READONLY_URL,  # type: ignore[dict-item]
        "AUDIT_DATABASE_URL": AUDIT_URL,  # type: ignore[dict-item]
        "AGENT_ENABLED": "true",
        "AGENT_DATABASE_URL": AGENT_URL,  # type: ignore[dict-item]
        "QUERYABLE_SCHEMA": SHOP,
        "QUERYABLE_TABLES": ",".join(dataset.TABLES),
        "API_KEYS": ",".join(f"{c}:{hash_api_key(k)}" for c, k in KEYS.items()),
        "API_KEY": "",
        **extra,
    }


def text_of(result: CallToolResult) -> str:
    (content,) = result.content
    assert isinstance(content, TextContent)
    return content.text


@pytest.fixture()
def app(owner):
    cfg = make_settings(
        **environment(
            MCP_ENABLED="true", AGENT_EXECUTION="inline", CACHE_TTL_SECONDS="0"
        )
    )

    # The question is asked twice: once directly, once by the run.
    recorded = replace(MILESTONE, sql={QUESTION: MILESTONE.sql[QUESTION] * 2})

    def resources_factory(_cfg) -> Resources:
        engine = build_engine(cfg)
        resources = Resources(
            engine=engine,
            session_factory=sessionmaker(bind=engine),
            redis=fakeredis.FakeRedis(decode_responses=True),
            llm=LLMClient(AgentReplayProvider(recorded), cfg),
            schema=SchemaProvider(cfg),
            audit=build_audit_log(cfg),
        )
        resources.agent = build_agent_services(cfg, resources)
        return resources

    return create_app(cfg, resources_factory=resources_factory)


@asynccontextmanager
async def connect(app, client_id: str) -> AsyncIterator[Client]:
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://test",
            headers={"x-api-key": KEYS[client_id]},
        ) as http,
        Client(streamable_http_client("http://test/mcp", http_client=http)) as client,  # type: ignore[arg-type]
    ):
        yield client


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    return result.structured_content


def test_an_mcp_client_investigates_the_milestone_question(app, owner):
    async def test():
        async with connect(app, "acme") as client:
            scope = await call(client, "describe_scope")
            answer = await call(client, "ask_data", question=QUESTION)
            run = await call(
                client,
                "start_analysis",
                objective=MILESTONE.objective,
                as_of=MILESTONE.as_of.isoformat(),
            )
            for _ in range(500):
                view = await call(client, "get_run", run_id=run["id"])
                if view["run"]["status"] not in {
                    "queued",
                    "planning",
                    "executing",
                    "analysing",
                    "reporting",
                }:
                    break
                await anyio.sleep(0.02)
            report = await client.call_tool("get_report", {"run_id": run["id"]})
        async with connect(app, "globex") as other:
            hidden = await other.call_tool("get_run", {"run_id": run["id"]})
        return scope, answer, view, text_of(report), hidden

    scope, answer, view, report, hidden = anyio.run(test)

    assert {t["name"] for t in scope["tables"]} == set(dataset.TABLES)
    assert answer["row_count"] > 0
    assert view["run"]["status"] == "completed", view
    assert "Uganda" in report and "-83.3%" in report
    assert hidden.is_error and "run_not_found" in text_of(hidden)
    with owner.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT endpoint, client_id, run_id, step_id, outcome "
                "FROM audit.query_log WHERE client_id = 'acme' ORDER BY id"
            )
        ).all()
    # The question asked directly, then the run's one data step.
    assert [tuple(r) for r in rows[-2:]] == [
        ("mcp", "acme", None, None, "ok"),
        ("agent", "acme", view["run"]["id"], "s1", "ok"),
    ]


def test_a_stdio_process_is_its_keys_client(owner):
    agent = create_engine(AGENT_URL)  # type: ignore[arg-type]
    from agentic_data_analyst.agent.store import RunStore

    store = RunStore(agent, "agent", lease_seconds=60)
    acme_run, _ = store.create_run(
        NewRun("acme", "Which products?", MILESTONE.as_of), max_active=100
    )
    agent.dispose()
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "agentic_data_analyst.mcp_server"],
        env={
            "PATH": os.environ["PATH"],
            "SKIP_DOTENV": "1",
            "LOG_LEVEL": "WARNING",
            # Nothing here calls the model or Redis.
            "REDIS_URL": "redis://127.0.0.1:9/0",
            **environment(MCP_API_KEY=KEYS["globex"]),
        },
    )

    async def test():
        async with Client(server) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            scope = await call(client, "describe_scope")
            hidden = await client.call_tool("get_run", {"run_id": acme_run.id})
        return tools, scope, hidden

    tools, scope, hidden = anyio.run(test)

    assert {"ask_data", "start_analysis", "get_report"} <= tools
    assert {t["name"] for t in scope["tables"]} == set(dataset.TABLES)
    assert hidden.is_error and "run_not_found" in text_of(hidden)
