"""
The analysis planner (agent backlog PLAN-1 to PLAN-3): its strict output
schema, prompt, tolerant parsing, deterministic validation, renumbering
for re-plans, and the one re-prompt before ``plan_invalid``.
"""

import json
from datetime import date

import pytest
from ai_bi_analytics.agent.budget import RunBudget
from ai_bi_analytics.agent.models import Plan, PlanStep, RunUsage
from ai_bi_analytics.agent.planner import (
    PLAN_RULES,
    PlanInvalidError,
    Planner,
    PlanningFailedError,
    PlanRequest,
    build_plan_prompt,
    parse_plan,
    plan_response_format,
    renumber,
    topological_order,
    validate_plan,
)
from ai_bi_analytics.agent.tools import default_registry
from ai_bi_analytics.services.llm_client import LLMClient, LLMUsage

from tests.fakes import FakeProvider, plan_json

REGISTRY = default_registry()
BUDGET = RunBudget(max_steps=4, max_ask_data_calls=3, max_tokens=10_000, max_seconds=60)
REQUEST = PlanRequest(
    objective="Why did revenue drop?",
    as_of=date(2025, 12, 31),
    scope_description="Table orders",
    glossary="- revenue: sales",
)


def ask(step_id, question="Revenue per month?", depends_on=(), **expects):
    return PlanStep(
        step_id,
        "ask_data",
        {"question": question, "expects": expects},
        tuple(depends_on),
    )


def validate(plan, *, usage=RunUsage(), available=frozenset(), estimate=1000):
    validate_plan(
        plan,
        registry=REGISTRY,
        budget=BUDGET,
        usage=usage,
        available=available,
        ask_data_token_estimate=estimate,
    )


# ---------------------------------------------------------------------------
# Schema and prompt
# ---------------------------------------------------------------------------


def _strict_problems(node, path="$"):
    """Where a JSON schema breaks the strict structured-output rules."""
    problems = []
    if node.get("type") == "object":
        props = node.get("properties", {})
        if node.get("additionalProperties") is not False:
            problems.append(f"{path}: additionalProperties must be false")
        if sorted(node.get("required", [])) != sorted(props):
            problems.append(f"{path}: every property must be required")
        for name, child in props.items():
            problems += _strict_problems(child, f"{path}.{name}")
    if node.get("type") == "array":
        problems += _strict_problems(node["items"], f"{path}[]")
    return problems


def test_the_plan_schema_follows_the_strict_rules():
    response_format = plan_response_format(REGISTRY.names)

    assert response_format.name == "analysis_plan"
    assert _strict_problems(response_format.schema) == []
    step = response_format.schema["properties"]["steps"]["items"]
    assert step["properties"]["tool"]["enum"] == ["describe_scope", "ask_data"]


def test_the_prompt_tags_everything_that_is_not_ours():
    prompt = build_plan_prompt(
        REQUEST,
        catalogue=REGISTRY.catalogue(),
        budget=BUDGET,
        usage=RunUsage(ask_data_calls=1, steps_completed=1),
    )

    for tag in ("scope", "glossary", "tools", "as_of"):
        assert f"<{tag}>" in prompt
    assert "Limits: at most 3 steps, of which at most 2 ask_data steps." in prompt
    assert prompt.endswith("<objective>\nWhy did revenue drop?\n</objective>")
    assert "<previous_plan>" not in prompt
    # The rules are ours and static: nothing from the request is in them.
    assert "Why did revenue drop?" not in PLAN_RULES


def test_the_prompt_carries_evidence_failures_and_the_rejected_plan():
    request = PlanRequest(
        objective="o",
        as_of=date(2025, 1, 1),
        scope_description="s",
        evidence=("<evidence>\ne\n</evidence>",),
        failures=("<failed_step>\nf\n</failed_step>",),
    )

    prompt = build_plan_prompt(
        request,
        catalogue="c",
        budget=BUDGET,
        usage=RunUsage(),
        previous=("x" * 10_000, "bad ids"),
    )

    assert "<glossary>" not in prompt
    assert "<evidence>" in prompt and "<failed_step>" in prompt
    assert "<error>\nbad ids\n</error>" in prompt
    assert prompt.count("x") < 4100  # the rejected answer is capped


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_parse_plan():
    text = plan_json(
        {"question": "  Revenue?  ", "expects": {"measure": "revenue", "period": ""}},
        {"tool": "describe_scope", "question": "ignored"},
        assumptions=["a", "", 3, "b"],
        objective_restated="  Restated.  ",
    )

    plan = parse_plan(text, REGISTRY)

    assert plan.objective_restated == "Restated."
    assert plan.assumptions == ("a", "b")
    assert plan.steps[0].input == {
        "question": "Revenue?",
        "expects": {"measure": "revenue"},
    }
    assert plan.steps[1].input == {}  # describe_scope takes no question


def test_parse_plan_tolerates_missing_and_odd_fields():
    text = json.dumps(
        {
            "steps": [
                {"id": "s1", "tool": "ask_data", "question": 5, "expects": "x"},
                {"id": "s2", "tool": "unknown", "depends_on": "s1"},
            ],
            "extra": True,
        }
    )

    plan = parse_plan(text, REGISTRY)

    assert plan.objective_restated == "" and plan.limitation is None
    assert plan.steps[0].input == {}
    assert plan.steps[1] == PlanStep("s2", "unknown", {}, ())


@pytest.mark.parametrize(
    "text, problem",
    [
        ("not json", "wasn't a JSON object"),
        ("[1]", "wasn't a JSON object"),
        ('{"steps": {}}', '"steps" must be a list'),
        (json.dumps({"steps": [{}] * 51}), "the plan has 51 steps"),
        ('{"steps": [1]}', "step 1 isn't an object"),
    ],
)
def test_parse_plan_rejects(text, problem):
    with pytest.raises(PlanInvalidError, match=problem):
        parse_plan(text, REGISTRY)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_a_valid_plan_passes():
    validate(Plan((ask("s1"), ask("s2", depends_on=["s1"]))))
    validate(Plan((), limitation="No data for that."))
    validate(Plan((ask("s3", depends_on=["s1"]),)), available=frozenset({"s1"}))


@pytest.mark.parametrize(
    "plan, problem",
    [
        (Plan(()), 'must say why in "limitation"'),
        (Plan((ask("1x"),)), "step id '1x' must be a short identifier"),
        (Plan((PlanStep("s1", "drop_table", {}),)), "unknown tool 'drop_table'"),
        (Plan((PlanStep("s1", "ask_data", {}),)), "step s1: question: Field required"),
        (
            Plan((PlanStep("s1", "ask_data", {"question": "Revenue?", "sql": "x"}),)),
            "step s1: sql: Extra inputs are not permitted",
        ),
        (Plan((ask("s1", depends_on=["s9"]),)), "depends on unknown step 's9'"),
        (Plan((ask("s1"), ask("s1"))), "duplicate step ids: s1"),
        (
            Plan((ask("s1", depends_on=["s2"]), ask("s2", depends_on=["s1"]))),
            "steps s1, s2 depend on each other in a cycle",
        ),
        (
            Plan(tuple(PlanStep(f"d{i}", "describe_scope", {}) for i in range(5))),
            "the plan has 5 steps; at most 4 are left",
        ),
        (
            Plan(tuple(ask(f"s{i}") for i in range(4))),
            "the plan has 4 ask_data steps; at most 3 are left",
        ),
    ],
)
def test_validation_rejects(plan, problem):
    with pytest.raises(PlanInvalidError) as caught:
        validate(plan)

    assert problem in str(caught.value)


def test_validation_reports_every_problem_at_once():
    plan = Plan((ask("s1", depends_on=["x"]), PlanStep("s2", "nope", {})))

    with pytest.raises(PlanInvalidError) as caught:
        validate(plan)

    assert "unknown step 'x'" in str(caught.value)
    assert "unknown tool 'nope'" in str(caught.value)


def test_validation_counts_what_the_run_already_used():
    with pytest.raises(PlanInvalidError, match="at most 1 are left"):
        validate(Plan((ask("s3"), ask("s4"))), usage=RunUsage(ask_data_calls=2))
    with pytest.raises(PlanInvalidError, match="would need about 2000 tokens"):
        validate(Plan((ask("s1"), ask("s2"))), usage=RunUsage(9000, 0))


def test_validation_refuses_an_earlier_steps_id():
    with pytest.raises(PlanInvalidError, match="s1 is an earlier step's"):
        validate(Plan((ask("s1"),)), available=frozenset({"s1"}))


def test_topological_order_keeps_plan_order_where_it_can():
    a, b, c = ask("a", depends_on=["c"]), ask("b"), ask("c", depends_on=["s0"])

    assert [s.id for s in topological_order((a, b, c))] == ["b", "c", "a"]


def test_renumber_continues_after_earlier_steps():
    plan = Plan(
        (ask("x"), ask("y", depends_on=["x", "s1"])),
        objective_restated="o",
        assumptions=("a",),
        limitation="l",
    )

    renumbered = renumber(plan, ["s1", "s2", "other"])

    assert [(s.id, s.depends_on) for s in renumbered.steps] == [
        ("s3", ()),
        ("s4", ("s3", "s1")),
    ]
    assert (renumbered.objective_restated, renumbered.limitation) == ("o", "l")
    assert renumber(plan, []).steps[0].id == "s1"


# ---------------------------------------------------------------------------
# The planner
# ---------------------------------------------------------------------------


def make_planner(budget=BUDGET):
    return Planner(REGISTRY, budget, ask_data_token_estimate=100)


def test_make_plan_returns_the_plan_and_its_cost(settings):
    provider = FakeProvider(plans=[plan_json({"question": "Revenue?"})])

    plan, usage = make_planner().make_plan(
        LLMClient(provider, settings), REQUEST, usage=RunUsage()
    )

    assert [s.id for s in plan.steps] == ["s1"]
    assert usage == LLMUsage(10, 5)
    (call,) = provider.plan_calls
    assert call["system"] == PLAN_RULES
    assert call["model"] == settings.llm_plan_model
    assert call["max_tokens"] == settings.llm_plan_max_tokens


def test_make_plan_reprompts_once_with_the_reasons(settings):
    provider = FakeProvider(
        plans=[plan_json({"tool": "drop_table"}), plan_json({"question": "Revenue?"})]
    )

    plan, usage = make_planner().make_plan(
        LLMClient(provider, settings), REQUEST, usage=RunUsage()
    )

    assert plan.steps[0].tool == "ask_data"
    assert usage == LLMUsage(20, 10)
    retry = provider.plan_calls[1]["prompt"]
    assert "<previous_plan>" in retry and "unknown tool 'drop_table'" in retry


def test_make_plan_gives_up_after_the_reprompt(settings):
    provider = FakeProvider(plans=["nope", "nope"])

    with pytest.raises(PlanningFailedError) as caught:
        make_planner().make_plan(
            LLMClient(provider, settings), REQUEST, usage=RunUsage()
        )

    assert str(caught.value) == (
        "The planner couldn't produce a valid plan: the answer wasn't a JSON object."
    )
    assert caught.value.usage == LLMUsage(20, 10)


def test_make_plan_counts_its_own_tokens_against_the_budget(settings):
    budget = RunBudget(
        max_steps=4, max_ask_data_calls=3, max_tokens=114, max_seconds=60
    )
    provider = FakeProvider(plans=[plan_json({"question": "Revenue?"})] * 2)

    with pytest.raises(PlanningFailedError, match="would need about 100 tokens"):
        make_planner(budget).make_plan(
            LLMClient(provider, settings), REQUEST, usage=RunUsage()
        )
