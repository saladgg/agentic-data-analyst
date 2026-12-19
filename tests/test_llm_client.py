"""
LLM layer (audit ARCH-3, PERF-2): provider registry, the OpenAI provider's
client lifecycle, and the task-level client's structured output.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx2
import openai
import pytest
from agentic_data_analyst.core.errors import LLMUnavailableError
from agentic_data_analyst.services import llm_client
from agentic_data_analyst.services.llm_client import (
    LLMClient,
    LLMUsage,
    OpenAIProvider,
    build_provider,
    is_transient,
    register_provider,
    registered_providers,
)
from agentic_data_analyst.services.nl_to_sql import (
    MAX_ASSUMPTION_LENGTH,
    MAX_ASSUMPTIONS,
    SQLAnswer,
    parse_sql_response,
)
from agentic_data_analyst.services.query_executor import QueryResult
from pydantic import SecretStr

from tests.fakes import FakeProvider, fake_openai_provider

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def test_openai_is_registered_and_built_by_default(monkeypatch, settings):
    fake_openai_provider(monkeypatch, settings)

    assert "openai" in registered_providers()
    assert isinstance(build_provider(settings), OpenAIProvider)


def test_custom_provider_can_be_registered(monkeypatch, settings):
    monkeypatch.setattr(llm_client, "_PROVIDERS", dict(llm_client._PROVIDERS))
    fake = FakeProvider()
    register_provider("fake")(lambda _cfg: fake)
    monkeypatch.setattr(settings, "llm_provider", "fake")

    assert build_provider(settings) is fake


def test_unknown_provider_names_the_registered_ones(monkeypatch, settings):
    monkeypatch.setattr(settings, "llm_provider", "some-unknown-provider")

    with pytest.raises(ValueError, match="'some-unknown-provider'; registered: openai"):
        build_provider(settings)


# ---------------------------------------------------------------------------
# OpenAI provider
# ---------------------------------------------------------------------------


def test_one_sdk_client_with_a_timeout_and_no_retries_of_its_own(monkeypatch, settings):
    monkeypatch.setattr(settings, "llm_timeout_seconds", 12.5)

    provider = fake_openai_provider(monkeypatch, settings)

    assert provider._client.kwargs == {  # type: ignore[union-attr]
        "api_key": "sk-test",
        "timeout": 12.5,
        "max_retries": 0,
    }


@pytest.fixture()
def openai_server(monkeypatch, settings):
    """
    The real SDK against a local server that answers with ``replies`` in
    turn (status, headers, body), then with a completion. Returns
    (provider, replies, requests received, waits between tries).
    """
    replies: list[tuple[int, dict, dict]] = []
    received: list[str] = []
    waits: list[float] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            received.append(self.path)
            ok = {
                "id": "c",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "hello"},
                    }
                ],
            }
            status, headers, body = replies.pop(0) if replies else (200, {}, ok)
            data = json.dumps(body).encode()
            self.send_response(status)
            for name, value in {
                "content-type": "application/json",
                "content-length": str(len(data)),
                **headers,
            }.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/v1"
    monkeypatch.setenv("OPENAI_BASE_URL", url)
    monkeypatch.setattr(settings, "openai_api_key", SecretStr("sk-test"))
    monkeypatch.setattr(settings, "llm_max_retries", 2)
    provider = OpenAIProvider(settings)
    provider._sleep = waits.append
    yield provider, replies, received, waits
    provider.close()
    server.shutdown()
    server.server_close()


def api_error(code, type_=None):
    return {"error": {"message": "acct-123 ...", "type": type_ or code, "code": code}}


def ask(provider):
    return provider.complete(system="s", prompt="p", model="m", max_tokens=5)


@pytest.mark.parametrize(
    ("code", "type_"),
    [
        ("insufficient_quota", None),
        ("billing_hard_limit_reached", None),
        # What OpenAI answers now when the credit is spent.
        ("credit_balance_exhausted", "insufficient_quota"),
        # A code not yet known, of the quota type.
        ("some_new_quota_code", "insufficient_quota"),
    ],
)
def test_a_used_up_quota_fails_at_once(openai_server, caplog, code, type_):
    provider, replies, received, waits = openai_server
    replies += [(429, {}, api_error(code, type_))] * 5

    with pytest.raises(LLMUnavailableError) as exc:
        ask(provider)

    assert (len(received), waits) == (1, [])
    assert not exc.value.retryable
    assert "acct-123" not in exc.value.public_message
    assert "no credit left" in exc.value.public_message
    assert f"quota is used up ({code})" in caplog.text


@pytest.mark.parametrize("status", [408, 409, 429, 500, 503])
def test_what_may_pass_is_tried_again(openai_server, status):
    provider, replies, received, waits = openai_server
    replies += [(status, {}, api_error("rate_limit_exceeded"))] * 2

    assert ask(provider).text == "hello"
    assert len(received) == 3
    assert 0.25 <= waits[0] <= 0.5 <= waits[1] <= 1


def test_retries_end_and_say_that_it_may_pass(openai_server):
    provider, replies, received, _ = openai_server
    replies += [(503, {}, {})] * 5

    with pytest.raises(LLMUnavailableError) as exc:
        ask(provider)

    assert len(received) == 3 and exc.value.retryable


def test_a_rejected_request_is_not_tried_again(openai_server):
    provider, replies, received, _ = openai_server
    replies += [(401, {}, api_error("invalid_api_key"))]

    with pytest.raises(LLMUnavailableError) as exc:
        ask(provider)

    assert len(received) == 1 and not exc.value.retryable
    assert "check its key and settings" in exc.value.public_message


def test_what_may_pass_says_to_try_again(openai_server):
    provider, replies, _, _ = openai_server
    replies += [(503, {}, api_error("overloaded"))] * 5

    with pytest.raises(LLMUnavailableError) as exc:
        ask(provider)

    assert exc.value.retryable
    assert exc.value.public_message.endswith("Try again shortly.")


@pytest.mark.parametrize("asked, waited", [("7", 7.0), ("3600", None), ("soon", None)])
def test_retry_after_is_respected_within_reason(openai_server, asked, waited):
    provider, replies, _, waits = openai_server
    replies += [(429, {"retry-after": asked}, api_error("rate_limit_exceeded"))]

    ask(provider)

    assert waits[0] == waited if waited else waits[0] <= 0.5


def test_a_malformed_response_is_not_transient():
    request = httpx2.Request("POST", "http://test")
    error = openai.APIError("bad", request, body=None)

    assert not is_transient(error)


def test_close_closes_the_sdk_client(monkeypatch, settings):
    provider = fake_openai_provider(monkeypatch, settings)
    client = provider._client

    provider.close()

    assert client.closed  # type: ignore[union-attr]


def test_missing_key_starts_but_fails_requests(monkeypatch, settings, caplog):
    monkeypatch.setattr(settings, "openai_api_key", None)

    provider = OpenAIProvider(settings)
    provider.close()  # nothing to close

    assert "OPENAI_API_KEY is not set" in caplog.text
    with pytest.raises(LLMUnavailableError, match="not configured"):
        provider.complete(system="s", prompt="p", model="m", max_tokens=1)


def test_completion_is_stripped_and_carries_usage(monkeypatch, settings):
    provider = fake_openai_provider(monkeypatch, settings, content="  hi \n")

    completion = provider.complete(system="s", prompt="p", model="m", max_tokens=5)

    assert completion.text == "hi"
    assert completion.usage == LLMUsage(120, 30)


def test_hitting_max_tokens_is_logged(monkeypatch, settings, caplog):
    provider = fake_openai_provider(monkeypatch, settings, finish_reason="length")

    provider.complete(system="s", prompt="p", model="m", max_tokens=5)

    assert "hit max_tokens" in caplog.text


def test_usage_adds_up():
    assert LLMUsage(1, 2) + LLMUsage(10, 20) == LLMUsage(11, 22)


# ---------------------------------------------------------------------------
# Structured SQL answers
# ---------------------------------------------------------------------------


def test_json_answer_is_parsed():
    answer = parse_sql_response(
        json.dumps(
            {
                "sql": " SELECT 1 ",
                "tables_used": ["products", 7, " "],
                "assumptions": ["'top' means by revenue"],
            }
        )
    )

    assert answer == SQLAnswer(
        sql="SELECT 1",
        tables_used=("products",),
        assumptions=("'top' means by revenue",),
    )


@pytest.mark.parametrize(
    "text",
    [
        "SELECT name FROM products",
        '["SELECT 1"]',
        '{"query": "SELECT 1"}',
        '{"sql": 5}',
    ],
)
def test_non_conforming_answer_is_treated_as_sql(text):
    assert parse_sql_response(text) == SQLAnswer(sql=text)


def test_assumptions_are_bounded():
    answer = parse_sql_response(
        json.dumps(
            {
                "sql": "SELECT 1",
                "tables_used": "not a list",
                "assumptions": ["x" * 1000] * 20,
            }
        )
    )

    assert answer.tables_used == ()
    assert len(answer.assumptions) == MAX_ASSUMPTIONS
    assert all(len(a) == MAX_ASSUMPTION_LENGTH for a in answer.assumptions)


def test_generate_sql_returns_parsed_answer_and_usage(settings):
    provider = FakeProvider()
    provider.answer_json("SELECT 1", ["t"], ["a"])

    generated = LLMClient(provider, settings).generate_sql("q", "t(a int)\n")

    assert (generated.sql, generated.tables_used, generated.assumptions) == (
        "SELECT 1",
        ("t",),
        ("a",),
    )
    assert generated.usage == LLMUsage(10, 5)


def test_explain_returns_text_and_usage(settings):
    explained = LLMClient(FakeProvider(), settings).explain(
        "q", "SELECT 1", QueryResult([])
    )

    assert explained.text == "Fake explanation."
    assert explained.usage == LLMUsage(10, 5)


def test_client_close_closes_provider(settings):
    provider = FakeProvider()

    LLMClient(provider, settings).close()

    assert provider.closed
