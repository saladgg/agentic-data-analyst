"""
In-memory stand-ins for the app's external clients.
"""

import json
import re
from dataclasses import dataclass, field

from agentic_data_analyst.services.llm_client import (
    Completion,
    LLMUsage,
    ResponseFormat,
)

DEFAULT_SQL = "SELECT * FROM products;"
DEFAULT_EXPLANATION = "Fake explanation."


_OBJECTIVE = re.compile(r"<objective>\n(.*?)\n</objective>", re.DOTALL)


def plan_json(*steps: dict, limitation: str | None = None, **extra) -> str:
    """A planner answer; each step needs ``question`` (or None) at least."""
    return json.dumps(
        {
            "objective_restated": extra.get("objective_restated", "restated"),
            "assumptions": extra.get("assumptions", []),
            "limitation": limitation,
            "period": extra.get("period", {"from": None, "to": None}),
            "questions": extra.get("questions", []),
            "steps": [
                {
                    "id": step.get("id", f"s{i}"),
                    "tool": step.get("tool", "ask_data"),
                    "question": step.get("question"),
                    "expects": {
                        "period": None,
                        "segment": None,
                        "measure": None,
                        **step.get("expects", {}),
                    },
                    "compute": step.get("compute"),
                    "depends_on": step.get("depends_on", []),
                }
                for i, step in enumerate(steps, 1)
            ],
        }
    )


def narrative_json(**parts) -> str:
    """A narrator answer; ``recommendations`` as (text, finding ids) pairs."""
    return json.dumps(
        {
            "summary": parts.get("summary", []),
            "interpretation": parts.get("interpretation", []),
            "recommendations": [
                {"text": text, "finding_ids": ids}
                for text, ids in parts.get("recommendations", [])
            ],
            "next_questions": parts.get("next_questions", []),
            "caveats": parts.get("caveats", []),
        }
    )


@dataclass
class FakeProvider:
    """
    A ``ChatProvider``: SQL-generation requests (response format
    ``sql_query``) get ``sql``, planner requests (``analysis_plan``) get
    the next of ``plans`` (by default: ask the objective as one question),
    narrator requests (``report_narrative``) the next of ``narratives`` (by
    default something the checks reject, so the report uses templates),
    and everything else gets ``explanation``. ``sql`` is sent as-is: plain
    SQL exercises the fallback parser, a JSON string the structured-output
    path. Every call is recorded.
    """

    sql: str = DEFAULT_SQL
    explanation: str = DEFAULT_EXPLANATION
    plans: list[str] = field(default_factory=list)
    narratives: list[str] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=lambda: LLMUsage(10, 5))
    calls: list[dict] = field(default_factory=list)
    closed: bool = False
    name: str = "fake"

    def complete(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int,
        response_format: ResponseFormat | None = None,
    ) -> Completion:
        self.calls.append(
            {
                "system": system,
                "prompt": prompt,
                "model": model,
                "max_tokens": max_tokens,
                "response_format": response_format,
            }
        )
        if response_format is None:
            text = self.explanation
        elif response_format.name == "analysis_plan":
            text = self.plans.pop(0) if self.plans else self._echo_plan(prompt)
        elif response_format.name == "report_narrative":
            text = self.narratives.pop(0) if self.narratives else "no narrative"
        else:
            text = self.sql
        return Completion(text, self.usage)

    @staticmethod
    def _echo_plan(prompt: str) -> str:
        match = _OBJECTIVE.search(prompt)
        return plan_json({"question": match.group(1) if match else "?"})

    def close(self) -> None:
        self.closed = True

    def answer_json(self, sql: str, tables_used=(), assumptions=()) -> None:
        self.sql = json.dumps(
            {
                "sql": sql,
                "tables_used": list(tables_used),
                "assumptions": list(assumptions),
            }
        )

    def _named(self, name: str) -> list[dict]:
        return [
            c
            for c in self.calls
            if c["response_format"] is not None and c["response_format"].name == name
        ]

    @property
    def sql_calls(self) -> list[dict]:
        return self._named("sql_query")

    @property
    def plan_calls(self) -> list[dict]:
        return self._named("analysis_plan")

    @property
    def narrate_calls(self) -> list[dict]:
        return self._named("report_narrative")

    @property
    def explain_calls(self) -> list[dict]:
        return [c for c in self.calls if c["response_format"] is None]


DEFAULT_USAGE = object()


def fake_openai_provider(
    monkeypatch,
    settings,
    *,
    raises: Exception | None = None,
    content: str | None = "SELECT 1",
    usage: object = DEFAULT_USAGE,
    finish_reason: str = "stop",
    sent: list[dict] | None = None,
):
    """
    An ``OpenAIProvider`` whose SDK client is a stub: it records each
    request's kwargs in ``sent`` and answers with ``content`` (or raises).
    """
    from agentic_data_analyst.services import llm_client
    from pydantic import SecretStr

    if usage is DEFAULT_USAGE:
        usage = type("U", (), {"prompt_tokens": 120, "completion_tokens": 30})()

    class Completions:
        def create(self, **kwargs):
            if sent is not None:
                sent.append(kwargs)
            if raises:
                raise raises
            message = type("M", (), {"content": content})()
            choice = type(
                "C", (), {"message": message, "finish_reason": finish_reason}
            )()
            return type("R", (), {"choices": [choice], "usage": usage})()

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            self.chat = type("Chat", (), {"completions": Completions()})()

        def close(self):
            self.closed = True

    monkeypatch.setattr(llm_client, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(settings, "openai_api_key", SecretStr("sk-test"))
    provider = llm_client.OpenAIProvider(settings)
    provider._sleep = lambda _seconds: None
    return provider
