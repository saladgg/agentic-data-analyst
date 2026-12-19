"""
The MCP server (agent backlog MCP-1, MCP-2): the SDK's own client against
the app over streamable HTTP, and in-process as stdio would be. Postgres and
a real stdio process are in tests/integration/test_mcp_postgres.py.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import anyio
import httpx2
import pytest
from agentic_data_analyst.core.security import hash_api_key
from agentic_data_analyst.main import create_app
from agentic_data_analyst.mcp_server import __main__ as stdio
from agentic_data_analyst.mcp_server.http import request_principal
from agentic_data_analyst.mcp_server.server import Tools, build_mcp_server
from agentic_data_analyst.services.audit import AuditLog
from agentic_data_analyst.services.budget import SpendBudget
from fastapi import HTTPException
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent
from pydantic import SecretStr
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import OperationalError

from tests.fakes import plan_json
from tests.metric_helpers import metric_points

KEYS = {"acme": "acme-" + "k" * 40, "globex": "globex-" + "k" * 40}
RUN_TOOLS = {
    "start_analysis",
    "get_run",
    "answer_questions",
    "decide_plan",
    "get_report",
}
TERMINAL = {"completed", "failed", "cancelled"}


@pytest.fixture()
def mcp_settings(agent_settings):
    return agent_settings.model_copy(
        update={
            "mcp_enabled": True,
            "api_key": None,
            "api_keys": [f"{c}:{hash_api_key(k)}" for c, k in KEYS.items()],
        }
    )


@pytest.fixture()
def audit(resources, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    log = AuditLog(engine, None)
    log.table.metadata.create_all(engine)
    resources.audit = log
    yield log
    log.close()


@pytest.fixture()
def products(resources):
    """Rows the tools can see: they open their own sessions, as in the app."""
    with resources.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO products (name, category, revenue) VALUES "
                "('Laptop', 'Electronics', 1200), ('Shoes', 'Fashion', 200)"
            )
        )
    yield
    with resources.engine.begin() as conn:
        conn.execute(text("DELETE FROM products"))


@pytest.fixture()
def mcp_app(mcp_settings, resources, agent, audit):
    return create_app(mcp_settings, resources_factory=lambda _cfg: resources)


def run(test) -> Any:
    """Runs an async test body."""
    return anyio.run(test)


@asynccontextmanager
async def started(app) -> AsyncIterator[httpx2.AsyncClient]:
    """The app with its lifespan, and an HTTP client for it."""
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as http,
    ):
        yield http


@asynccontextmanager
async def connect(
    http: httpx2.AsyncClient, client_id: str, mode: str = "auto"
) -> AsyncIterator[Client]:
    http.headers["x-api-key"] = KEYS[client_id]
    transport = streamable_http_client("http://test/mcp", http_client=http)
    async with Client(transport, mode=mode) as client:  # type: ignore[arg-type]
        yield client


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    """The tool's structured result; fails the test on a tool error."""
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    return result.structured_content


async def error(client: Client, tool: str, **arguments: Any) -> str:
    """A tool error's message, without the SDK's prefix."""
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    return text_of(result).split(": ", 1)[1]


def text_of(result: CallToolResult) -> str:
    (content,) = result.content
    assert isinstance(content, TextContent)
    return content.text


async def wait_for(client: Client, run_id: str, statuses: set[str]) -> dict:
    for _ in range(500):
        view = await call(client, "get_run", run_id=run_id)
        if view["run"]["status"] in statuses:
            return view
        await anyio.sleep(0.01)
    raise AssertionError(f"run {run_id} is still {view['run']['status']}")


def audit_rows(log: AuditLog) -> list[dict]:
    with log.engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(select(log.table))]


# ---------------------------------------------------------------------------
# Over HTTP
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_the_tools_and_what_they_promise(mcp_app, mode):
    async def test():
        async with started(mcp_app) as http, connect(http, "acme", mode) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert client.instructions and "describe_scope" in client.instructions
        return tools

    tools = run(test)

    assert set(tools) == {"describe_scope", "ask_data", *RUN_TOOLS}
    read_only = {n for n, t in tools.items() if t.annotations.read_only_hint}
    assert read_only == {"describe_scope", "ask_data", "get_run", "get_report"}
    assert "client_id" not in str([t.input_schema for t in tools.values()])


def test_without_runs_only_questions(mcp_settings, resources):
    mcp_settings.agent_enabled = False
    app = create_app(mcp_settings, resources_factory=lambda _cfg: resources)

    async def test():
        async with started(app) as http, connect(http, "acme") as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert run(test) == {"describe_scope", "ask_data"}


def test_off_unless_enabled(client):
    assert client.post("/mcp", json={}).status_code == 404


@pytest.mark.parametrize("key", [None, "wrong-" + "k" * 40])
def test_every_request_needs_a_key(mcp_app, key):
    async def test():
        async with started(mcp_app) as http:
            headers = {"x-api-key": key} if key else {}
            return await http.post("/mcp", json={}, headers=headers)

    response = run(test)

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert response.headers["x-request-id"]


def test_scope_and_a_question_as_the_caller(mcp_app, fake_llm, audit, products):
    fake_llm.sql = "SELECT name FROM products"

    async def test():
        async with started(mcp_app) as http, connect(http, "acme") as client:
            scope = await call(client, "describe_scope")
            answer = await call(client, "ask_data", question="Which products?")
        return scope, answer

    scope, answer = run(test)

    assert "products" in {t["name"] for t in scope["tables"]}
    assert answer["sql"].startswith("SELECT name FROM products")
    assert {"name": "Laptop"} in answer["result"]
    assert answer["explanation"] is None  # not asked for
    (row,) = audit_rows(audit)
    assert (row["endpoint"], row["client_id"]) == ("mcp", "acme")
    assert row["request_id"] not in {"-", None} and row["outcome"] == "ok"
    sql_calls = [c for c in fake_llm.calls if c["response_format"].name == "sql_query"]
    assert len(sql_calls) == 1 and len(fake_llm.calls) == 1


def test_bad_input_is_named(mcp_app, fake_llm):
    async def test():
        async with started(mcp_app) as http, connect(http, "acme") as client:
            short = await error(client, "ask_data", question="ab")
            many = await error(client, "ask_data", question="Rows?", limit=10**6)
            run_id = await error(client, "get_run", run_id="not-a-uuid")
        return short, many, run_id

    short, many, run_id = run(test)

    assert short.startswith("invalid_input: question:") and "at least 3" in short
    assert many.startswith("invalid_input: limit:")
    assert "run_id" in run_id
    assert fake_llm.calls == []


def test_an_analysis_from_start_to_report(mcp_app, fake_llm, products):
    fake_llm.sql = "SELECT name, revenue FROM products"

    async def test():
        async with started(mcp_app) as http, connect(http, "acme") as client:
            started_run = await call(
                client, "start_analysis", objective="Which products sell?"
            )
            done = await wait_for(client, started_run["id"], TERMINAL)
            report = await client.call_tool("get_report", {"run_id": started_run["id"]})
            short = await client.call_tool(
                "get_report", {"run_id": started_run["id"], "profile": "executive"}
            )
        return started_run, done, report, short

    started_run, done, report, short = run(test)

    assert started_run["status"] == "queued"
    assert done["run"]["status"] == "completed" and done["oversight"] is None
    text = text_of(report)
    assert text.startswith("# ") and "SELECT name, revenue FROM products" in text
    assert "SELECT" not in text_of(short)  # no method in that profile


def test_a_question_and_an_approval_over_mcp(mcp_app, fake_llm, products):
    fake_llm.sql = "SELECT name FROM products"
    question = {"about": "metric", "text": "By what?", "options": ["A", "B"]}
    fake_llm.plans = [
        plan_json(questions=[question]),
        plan_json({"question": "Which products?"}),
    ]

    async def test():
        async with started(mcp_app) as http, connect(http, "acme") as client:
            run_id = (
                await call(
                    client,
                    "start_analysis",
                    objective="How are we doing?",
                    plan_approval=True,
                )
            )["id"]
            asking = await wait_for(client, run_id, {"needs_input"})
            await call(client, "answer_questions", run_id=run_id, answers=["A"])
            waiting = await wait_for(client, run_id, {"awaiting_approval"})
            (approval,) = waiting["oversight"]["approvals"]
            await call(
                client,
                "decide_plan",
                run_id=run_id,
                approval_id=approval["id"],
                approve=True,
                comment="Fine",
            )
            done = await wait_for(client, run_id, TERMINAL)
        return asking, done

    asking, done = run(test)

    assert asking["oversight"]["clarification"]["questions"][0]["text"] == "By what?"
    assert done["run"]["status"] == "completed"


def test_rejecting_a_plan_cancels_the_run(mcp_app):
    async def test():
        async with started(mcp_app) as http, connect(http, "acme") as client:
            run_id = (
                await call(
                    client, "start_analysis", objective="Products?", plan_approval=True
                )
            )["id"]
            waiting = await wait_for(client, run_id, {"awaiting_approval"})
            (approval,) = waiting["oversight"]["approvals"]
            return await call(
                client,
                "decide_plan",
                run_id=run_id,
                approval_id=approval["id"],
                approve=False,
            )

    assert run(test)["status"] == "cancelled"


def test_another_clients_run_is_not_found(mcp_app, mcp_settings):
    mcp_settings.agent_execution = "worker"  # it stays queued

    async def test():
        async with started(mcp_app) as http:
            async with connect(http, "acme") as acme:
                run_id = (await call(acme, "start_analysis", objective="Products?"))[
                    "id"
                ]
            async with connect(http, "globex") as globex:
                return [
                    await error(globex, "get_run", run_id=run_id),
                    await error(globex, "get_report", run_id=run_id),
                    await error(
                        globex, "answer_questions", run_id=run_id, answers=["A"]
                    ),
                    await error(
                        globex,
                        "decide_plan",
                        run_id=run_id,
                        approval_id=run_id,
                        approve=True,
                    ),
                ]

    for message in run(test):
        assert message.startswith("run_not_found:"), message


def test_used_up_budget_is_a_tool_error(mcp_app, mcp_settings, fake_redis):
    mcp_settings.client_daily_token_budget = 100
    client_key, _ = SpendBudget(fake_redis, mcp_settings)._keys("acme")
    fake_redis.set(client_key, 100)

    async def test():
        async with started(mcp_app) as http, connect(http, "acme") as client:
            return [
                await error(client, "start_analysis", objective="Products?"),
                await error(client, "ask_data", question="Products?"),
            ]

    for message in run(test):
        assert message.startswith("budget_exceeded:"), message


def test_the_rate_limit_counts_what_the_api_counts(
    mcp_app, mcp_settings, fake_llm, products
):
    mcp_settings.rate_limit_requests = 1
    fake_llm.sql = "SELECT name FROM products"

    async def test():
        async with started(mcp_app) as http, connect(http, "acme") as client:
            await call(client, "ask_data", question="Products?")
            await call(client, "describe_scope")  # not counted
            return await error(client, "ask_data", question="Products?")

    message = run(test)

    assert message.startswith("rate_limited:") and "seconds" in message
    outcomes = {
        (labels["tool"], labels["outcome"])
        for labels, _ in metric_points()["aibi.mcp.calls"]
    }
    assert {("ask_data", "ok"), ("ask_data", "rate_limited")} <= outcomes


# ---------------------------------------------------------------------------
# Over stdio
# ---------------------------------------------------------------------------


def in_process(test):
    """Serves the stdio server to an in-process client instead of stdin."""

    def serve(server):
        async def session():
            async with Client(server) as client:
                await test(client)

        anyio.run(session)

    return serve


def test_stdio_acts_as_the_keys_client(
    mcp_settings, resources, agent, audit, fake_llm, products
):
    mcp_settings.mcp_api_key = SecretStr(KEYS["globex"])
    fake_llm.sql = "SELECT name FROM products"
    seen = {}

    async def test(client):
        seen["answer"] = await call(client, "ask_data", question="Which products?")
        seen["tools"] = {t.name for t in (await client.list_tools()).tools}

    code = stdio.main(
        mcp_settings, resources_factory=lambda _cfg: resources, serve=in_process(test)
    )

    assert code == 0
    assert {"name": "Laptop"} in seen["answer"]["result"] and RUN_TOOLS <= seen["tools"]
    (row,) = audit_rows(audit)
    assert (row["client_id"], row["endpoint"]) == ("globex", "mcp")
    assert row["request_id"].startswith("mcp-")


@pytest.mark.parametrize("key", [None, "not-a-key-" + "k" * 30])
def test_stdio_needs_a_clients_key(mcp_settings, key, capfd):
    mcp_settings.mcp_api_key = SecretStr(key) if key else None

    assert stdio.main(mcp_settings, resources_factory=pytest.fail) == 2
    assert "MCP_API_KEY" in capfd.readouterr().err


def test_stdio_checks_the_roles_like_the_api(mcp_settings, resources):
    mcp_settings.mcp_api_key = SecretStr(KEYS["acme"])
    mcp_settings.agent_enabled = False
    resources.agent = None
    served = []

    stdio.main(mcp_settings, lambda _cfg: resources, serve=served.append)

    assert len(served) == 1


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class Unavailable(Exception):
    pgcode = "08006"  # connection failure


@pytest.mark.parametrize(
    "exc, message",
    [
        (
            HTTPException(429, headers={"Retry-After": "7"}),
            "rate_limited: Rate limit exceeded. Try again in 7 seconds.",
        ),
        (
            HTTPException(429),
            "rate_limited: Rate limit exceeded. Try again in a few seconds.",
        ),
        (
            OperationalError("SELECT 1", {}, Unavailable("closed")),
            "dependency_unavailable: A backing service is unavailable. "
            "Try again shortly.",
        ),
        (
            RedisConnectionError("down"),
            "dependency_unavailable: A backing service is unavailable. "
            "Try again shortly.",
        ),
        (RuntimeError("secret detail"), "internal_error: Internal server error."),
    ],
)
def test_errors_keep_their_code_and_lose_their_detail(exc, message):
    assert str(Tools._tool_error(exc)) == message


def test_a_crash_is_logged_and_counted(mcp_settings, resources, caplog):
    tools = Tools(mcp_settings, lambda: resources, lambda _ctx: _principal("acme"))

    with pytest.raises(ToolError, match="internal_error"):
        with tools.call("describe_scope", None, limited=False):  # type: ignore[arg-type]
            raise RuntimeError("boom")

    assert "MCP tool describe_scope failed" in caplog.text
    with pytest.raises(ToolError, match="already"):
        with tools.call("describe_scope", None, limited=False):  # type: ignore[arg-type]
            raise ToolError("already a tool error")


def test_without_runs_the_run_tools_have_nothing(mcp_settings, resources):
    resources.agent = None
    tools = Tools(mcp_settings, lambda: resources, lambda _ctx: _principal("acme"))

    with pytest.raises(ToolError, match="not enabled"):
        tools.agent  # noqa: B018


def test_a_request_without_a_principal_is_refused():
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=None))

    with pytest.raises(ToolError, match="unauthorized"):
        request_principal(ctx)  # type: ignore[arg-type]


def test_the_server_only_reads_its_resources_when_called(mcp_settings):
    def never():
        raise AssertionError("read at build time")

    assert build_mcp_server(mcp_settings, never, never).name == mcp_settings.app_name


def _principal(client_id):
    from agentic_data_analyst.core.security import Principal

    return Principal(client_id)
