"""
The run API (agent backlog RUN-7, RUN-9): submit, poll, steps, events,
plans, evidence, cancel, idempotency, limits, and client isolation on every
route (invariant I-3).
Runs execute inline (TestClient waits for the background task).
"""

import uuid

import pytest
from agentic_data_analyst.api.deps import verify_api_key
from agentic_data_analyst.core.security import Principal

from tests.fakes import plan_json

RUNS = "/api/v1/runs"
OBJECTIVE = {"objective": "Which products do we sell?", "as_of": "2025-12-31"}


def as_client(app, client_id):
    app.dependency_overrides[verify_api_key] = lambda: Principal(client_id)


def worker_mode(agent_settings):
    """Submitted runs stay queued (no worker in the tests)."""
    agent_settings.agent_execution = "worker"


def test_routes_are_absent_unless_enabled(client):
    assert client.post(RUNS, json=OBJECTIVE).status_code == 404
    assert client.get(f"{RUNS}/{uuid.uuid4()}").status_code == 404


def test_submit_runs_inline_and_completes(agent_client, fake_llm):
    fake_llm.sql = "SELECT name FROM products"

    response = agent_client.post(RUNS, json=OBJECTIVE)

    assert response.status_code == 202
    body = response.json()
    run_id = body["id"]
    assert response.headers["location"] == f"{RUNS}/{run_id}"
    assert body["status"] == "queued" and body["as_of"] == "2025-12-31"

    run = agent_client.get(f"{RUNS}/{run_id}").json()
    assert run["status"] == "completed"
    assert run["error"] is None and run["cancel_requested"] is False
    assert run["usage"] == {  # the planner's call and the step's
        "input_tokens": 20,
        "output_tokens": 10,
        "ask_data_calls": 1,
        "steps_completed": 1,
        "by_task": {
            task: {"input_tokens": 10, "output_tokens": 5, "estimated_cost_usd": None}
            for task in ("plan", "sql")
        },
        "estimated_cost_usd": None,  # no prices configured
    }
    assert run["plan"] == [
        {
            "id": "s1",
            "tool": "ask_data",
            "input": {"question": OBJECTIVE["objective"], "expects": {}},
            "depends_on": [],
        }
    ]
    assert run["plan_version"] == 1 and run["limitation"] is None

    (step,) = agent_client.get(f"{RUNS}/{run_id}/steps").json()["steps"]
    assert step["status"] == "completed" and step["error"] is None
    assert step["output"]["sql"].startswith("SELECT")
    assert step["output"]["evidence_id"]

    events = agent_client.get(f"{RUNS}/{run_id}/events").json()
    assert [e["type"] for e in events["events"]][-1] == "status"
    assert events["events"][-1]["payload"]["to"] == "completed"
    newer = agent_client.get(
        f"{RUNS}/{run_id}/events", params={"after": events["next_after"]}
    ).json()
    assert newer == {"events": [], "next_after": events["next_after"]}


def test_as_of_defaults_to_today(agent_client):
    from datetime import UTC, datetime

    body = agent_client.post(RUNS, json={"objective": "Which products?"}).json()

    assert body["as_of"] == datetime.now(UTC).date().isoformat()


def test_failed_run_reports_its_error(agent_client, agent_settings, fake_llm):
    fake_llm.sql = "SELECT * FROM secret_table"

    agent_settings.agent_max_replans = 0

    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    run = agent_client.get(f"{RUNS}/{run_id}").json()
    assert run["status"] == "failed"
    assert run["error"]["code"] == "tool_failed"
    (step,) = agent_client.get(f"{RUNS}/{run_id}/steps").json()["steps"]
    assert step["error"]["code"] == "unsafe_sql"


def test_plan_history_shows_replans_with_reasons(agent_client, fake_llm):
    fake_llm.sql = "SELECT * FROM secret_table"
    fake_llm.plans = [
        plan_json(
            {"question": "Which secret things?", "expects": {"segment": "thing"}},
            assumptions=["Things are rows."],
        )
    ]

    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    history = agent_client.get(f"{RUNS}/{run_id}/plan").json()
    first, second = history["superseded"]
    assert (first["version"], first["reason"]) == (1, None)
    assert first["assumptions"] == ["Things are rows."]
    assert first["steps"][0]["input"]["expects"] == {"segment": "thing"}
    assert second["version"] == 2 and "unsafe_sql" in second["reason"]
    current = history["current"]
    assert current["version"] == 3 and current["steps"][0]["id"] == "s3"
    assert agent_client.get(f"{RUNS}/{run_id}").json()["plan_version"] == 3


def test_plan_history_of_an_unplanned_run(agent_client, agent_settings):
    worker_mode(agent_settings)
    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    assert agent_client.get(f"{RUNS}/{run_id}/plan").json() == {
        "current": None,
        "superseded": [],
    }


def test_a_limitation_is_reported(agent_client, fake_llm):
    fake_llm.plans = [plan_json(limitation="No marketing data.")]

    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    run = agent_client.get(f"{RUNS}/{run_id}").json()
    assert run["status"] == "completed"
    assert (run["plan"], run["limitation"]) == ([], "No marketing data.")


def test_evidence_lists_provenance_and_serves_rows(agent_client, fake_llm):
    # The runner's sessions don't see the test's uncommitted rows, so the
    # result is empty here; tests/test_agent_tools.py covers typed rows.
    fake_llm.sql = "SELECT name, revenue FROM products"

    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    (item,) = agent_client.get(f"{RUNS}/{run_id}/evidence").json()["evidence"]
    assert "rows" not in item
    assert item["step_id"] == "s1" and item["source"] == "llm"
    assert item["sql"].startswith("SELECT") and item["executed_at"]
    assert item["sql_model"] and item["scope_fingerprint"]
    assert (item["row_count"], item["columns"], item["roles"]) == (0, [], {})

    detail = agent_client.get(f"{RUNS}/{run_id}/evidence/{item['id']}").json()
    assert detail == {**item, "rows": []}


def share_run(agent_client, fake_llm) -> str:
    fake_llm.sql = (
        "SELECT 'Kenya' AS country, 3 AS revenue "
        "FROM (SELECT COUNT(*) AS n FROM products) AS one "
        "UNION ALL SELECT 'Uganda', 1 FROM (SELECT COUNT(*) AS n FROM products) AS one"
    )
    fake_llm.plans = [
        plan_json(
            {
                "question": "Revenue per country?",
                "expects": {"segment": "country", "measure": "revenue"},
            },
            {"tool": "compute", "compute": {"op": "share", "input": "s1"}},
            period={"from": "2025-01-01", "to": "2025-12-31"},
        )
    ]
    return agent_client.post(RUNS, json=OBJECTIVE).json()["id"]


def test_findings_and_metrics(agent_client, fake_llm):
    run_id = share_run(agent_client, fake_llm)

    assert agent_client.get(f"{RUNS}/{run_id}").json()["status"] == "completed"
    plan = agent_client.get(f"{RUNS}/{run_id}/plan").json()["current"]
    assert plan["period"] == {"start": "2025-01-01", "end": "2025-12-31"}
    metrics = agent_client.get(f"{RUNS}/{run_id}/metrics").json()["metrics"]
    assert [(m["id"], m["segment"], m["value"]) for m in metrics] == [
        ("s2m1", "Kenya", "75.0000"),
        ("s2m2", "Uganda", "25.0000"),
    ]
    (finding,) = agent_client.get(f"{RUNS}/{run_id}/findings").json()["findings"]
    assert (finding["kind"], finding["topic"], finding["segment"]) == (
        "comparison",
        "largest_share",
        "Kenya",
    )
    assert finding["validated"] is True and finding["caveats"] == []
    assert finding["metrics"] == [metrics[0]]
    assert metrics[0]["denominator"] == {
        "label": "revenue of all 2 segments returned",
        "value": "4",
    }
    evidence = agent_client.get(f"{RUNS}/{run_id}/evidence").json()["evidence"]
    assert finding["evidence_ids"] == [evidence[0]["id"]]


def test_unknown_evidence_is_not_found(agent_client, agent_settings):
    worker_mode(agent_settings)
    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    response = agent_client.get(f"{RUNS}/{run_id}/evidence/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.json()["code"] == "evidence_not_found"


def test_other_clients_evidence_is_not_found(agent_app, agent_client, fake_llm):
    fake_llm.sql = "SELECT name FROM products"
    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]
    (item,) = agent_client.get(f"{RUNS}/{run_id}/evidence").json()["evidence"]
    as_client(agent_app, "intruder")

    response = agent_client.get(f"{RUNS}/{run_id}/evidence/{item['id']}")

    assert response.status_code == 404
    assert response.json()["code"] == "run_not_found"


def test_idempotency_key(agent_client, agent_settings):
    worker_mode(agent_settings)
    headers = {"Idempotency-Key": "order-42"}

    first = agent_client.post(RUNS, json=OBJECTIVE, headers=headers)
    again = agent_client.post(RUNS, json=OBJECTIVE, headers=headers)
    other = agent_client.post(
        RUNS, json={**OBJECTIVE, "objective": "Something else"}, headers=headers
    )

    assert first.status_code == 202
    assert again.status_code == 200
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == first.json()["id"]
    assert other.status_code == 422
    assert other.json()["code"] == "idempotency_conflict"


def test_bad_idempotency_key_is_rejected(agent_client):
    response = agent_client.post(
        RUNS, json=OBJECTIVE, headers={"Idempotency-Key": "has spaces"}
    )

    assert response.status_code == 422


def test_active_runs_are_capped(agent_client, agent_settings):
    worker_mode(agent_settings)
    agent_settings.agent_max_active_runs_per_client = 1

    assert agent_client.post(RUNS, json=OBJECTIVE).status_code == 202
    response = agent_client.post(RUNS, json=OBJECTIVE)

    assert response.status_code == 429
    assert response.json()["code"] == "too_many_active_runs"


def test_used_up_daily_budget_refuses_submission(
    agent_client, agent_settings, fake_redis
):
    agent_settings.client_daily_token_budget = 100
    from agentic_data_analyst.services.budget import SpendBudget

    client_key, _ = SpendBudget(fake_redis, agent_settings)._keys("test-client")
    fake_redis.set(client_key, 100)

    response = agent_client.post(RUNS, json=OBJECTIVE)

    assert response.status_code == 429
    assert response.json()["code"] == "budget_exceeded"


def test_cancel_a_queued_run(agent_client, agent_settings):
    worker_mode(agent_settings)
    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    cancelled = agent_client.post(f"{RUNS}/{run_id}/cancel")
    again = agent_client.post(f"{RUNS}/{run_id}/cancel")

    assert cancelled.status_code == 202
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["cancel_requested"] is True
    assert again.status_code == 409
    assert again.json()["code"] == "run_not_cancellable"


def test_list_runs(agent_client, agent_settings):
    worker_mode(agent_settings)
    first = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]
    second = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]
    agent_client.post(f"{RUNS}/{first}/cancel")

    everything = agent_client.get(RUNS).json()["runs"]
    queued = agent_client.get(RUNS, params={"status": "queued"}).json()["runs"]

    assert [r["id"] for r in everything] == [second, first]
    assert [r["id"] for r in queued] == [second]
    assert agent_client.get(RUNS, params={"limit": 0}).status_code == 422


def test_the_list_says_what_each_run_found(agent_client, fake_llm):
    found = share_run(agent_client, fake_llm)
    fake_llm.sql = "SELECT name FROM products"
    nothing = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    listed = agent_client.get(RUNS).json()["runs"]

    words = "Kenya made up 75% of revenue of all 2 segments returned."
    assert {r["id"]: r["headline"] for r in listed} == {found: words, nothing: None}
    report = agent_client.get(f"{RUNS}/{found}/report").json()
    (finding,) = report["sections"][2]["blocks"]
    assert "".join(s["text"] for s in finding["statement"]).startswith(words)


@pytest.mark.parametrize(
    "method, suffix",
    [
        ("get", ""),
        ("get", "/steps"),
        ("get", "/events"),
        ("get", "/plan"),
        ("get", "/evidence"),
        ("get", "/metrics"),
        ("get", "/findings"),
        ("get", "/oversight"),
        ("post", "/cancel"),
    ],
)
def test_other_clients_runs_are_not_found(
    agent_app, agent_client, agent_settings, method, suffix
):
    worker_mode(agent_settings)
    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]
    as_client(agent_app, "intruder")

    response = getattr(agent_client, method)(f"{RUNS}/{run_id}{suffix}")

    assert response.status_code == 404
    assert response.json()["code"] == "run_not_found"
    assert run_id not in response.text
    assert agent_client.get(RUNS).json()["runs"] == []


def test_malformed_run_ids_are_rejected(agent_client):
    assert agent_client.get(f"{RUNS}/not-a-uuid").status_code == 422


@pytest.mark.parametrize("objective", ["", "ab", "x" * 1001])
def test_objective_is_validated(agent_client, objective):
    response = agent_client.post(RUNS, json={"objective": objective})

    assert response.status_code == 422
    assert "objective" in response.json()["detail"]


def test_runs_need_an_api_key(agent_app, agent_client):
    del agent_app.dependency_overrides[verify_api_key]

    assert agent_client.post(RUNS, json=OBJECTIVE).status_code == 401
    assert agent_client.get(RUNS).status_code == 401


# ---------------------------------------------------------------------------
# Questions and approvals (HITL-1, HITL-2)
# ---------------------------------------------------------------------------


def test_answering_a_run_that_asks(agent_client, fake_llm):
    fake_llm.sql = "SELECT name FROM products"
    question = {"about": "metric", "text": "By what?", "options": ["Sales", "Orders"]}
    fake_llm.plans = [plan_json(questions=[question])]
    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]
    url = f"{RUNS}/{run_id}"

    run = agent_client.get(url).json()
    assert run["status"] == "needs_input" and run["wait_expires_at"]
    asked = agent_client.get(f"{url}/oversight").json()
    assert asked["clarification"]["questions"] == [question]
    assert asked["clarification"]["answers"] is None and asked["approvals"] == []
    wrong = agent_client.post(f"{url}/input", json={"answers": ["Sales", "Orders"]})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "invalid_answers")
    for bad in ([], [" \u0000 "], ["x" * 501]):
        response = agent_client.post(f"{url}/input", json={"answers": bad})
        assert response.json()["code"] == "invalid_request"

    answered = agent_client.post(f"{url}/input", json={"answers": ["Orders"]})

    assert answered.status_code == 202
    assert answered.json()["status"] == "planning"
    assert agent_client.get(url).json()["status"] == "completed"
    clarification = agent_client.get(f"{url}/oversight").json()["clarification"]
    assert clarification["answers"] == ["Orders"]
    assert clarification["answered_by"] == "test-client"
    again = agent_client.post(f"{url}/input", json={"answers": ["Orders"]})
    assert (again.status_code, again.json()["code"]) == (409, "run_not_waiting")


def plan_to_approve(agent_client, fake_llm):
    fake_llm.sql = "SELECT name FROM products"
    body = {**OBJECTIVE, "plan_approval": True}
    run_id = agent_client.post(RUNS, json=body).json()["id"]
    url = f"{RUNS}/{run_id}"
    (approval,) = agent_client.get(f"{url}/oversight").json()["approvals"]
    return url, approval


def test_approving_a_plan_runs_it(agent_client, fake_llm):
    url, approval = plan_to_approve(agent_client, fake_llm)
    run = agent_client.get(url).json()
    assert run["status"] == "awaiting_approval" and run["plan_approval"] is True
    assert approval["kind"] == "plan" and approval["decision"] is None
    assert approval["steps"] == run["plan"]
    assert approval["estimated_tokens"] == 3015

    response = agent_client.post(
        f"{url}/approvals/{approval['id']}",
        json={"decision": "approve", "comment": " Fine\u0000. "},
    )

    assert response.status_code == 202 and response.json()["status"] == "executing"
    assert agent_client.get(url).json()["status"] == "completed"
    (approval,) = agent_client.get(f"{url}/oversight").json()["approvals"]
    assert (approval["decision"], approval["decided_by"], approval["comment"]) == (
        "approved",
        "test-client",
        "Fine.",
    )


def test_rejecting_a_plan_cancels_the_run(agent_client, fake_llm):
    url, approval = plan_to_approve(agent_client, fake_llm)
    decision = f"{url}/approvals/{approval['id']}"

    rejected = agent_client.post(decision, json={"decision": "reject", "comment": None})
    after = agent_client.post(decision, json={"decision": "approve"})

    assert rejected.status_code == 202
    assert rejected.json()["status"] == "cancelled"
    assert rejected.json()["error"]["code"] == "approval_rejected"
    assert rejected.json()["cancel_requested"] is False
    assert (after.status_code, after.json()["code"]) == (409, "run_not_waiting")
    assert fake_llm.sql_calls == []


def test_only_the_runs_client_can_reply(agent_app, agent_client, fake_llm):
    url, approval = plan_to_approve(agent_client, fake_llm)
    unknown = agent_client.post(
        f"{url}/approvals/{uuid.uuid4()}", json={"decision": "approve"}
    )
    assert (unknown.status_code, unknown.json()["code"]) == (404, "approval_not_found")
    as_client(agent_app, "intruder")

    for path, body in (
        (f"approvals/{approval['id']}", {"decision": "approve"}),
        ("input", {"answers": ["Anything"]}),
    ):
        response = agent_client.post(f"{url}/{path}", json=body)
        assert response.status_code == 404
        assert response.json()["code"] == "run_not_found"

    as_client(agent_app, "test-client")
    assert agent_client.get(url).json()["status"] == "awaiting_approval"


def test_replies_are_left_to_the_worker_outside_inline_mode(
    agent_client, agent_settings, fake_llm
):
    url, approval = plan_to_approve(agent_client, fake_llm)
    question = {"about": "metric", "text": "By what?", "options": ["Sales", "Orders"]}
    fake_llm.plans = [plan_json(questions=[question])]
    asking = f"{RUNS}/{agent_client.post(RUNS, json=OBJECTIVE).json()['id']}"
    worker_mode(agent_settings)

    decision = {"decision": "approve"}
    agent_client.post(f"{url}/approvals/{approval['id']}", json=decision)
    agent_client.post(f"{asking}/input", json={"answers": ["Sales"]})

    assert agent_client.get(url).json()["status"] == "executing"
    assert agent_client.get(asking).json()["status"] == "planning"


# ---------------------------------------------------------------------------
# Reports (RPT-6)
# ---------------------------------------------------------------------------


@pytest.fixture()
def reported(agent_client, fake_llm):
    """The id of a completed run."""
    fake_llm.sql = "SELECT name FROM products"
    return agent_client.post(RUNS, json=OBJECTIVE).json()["id"]


def test_a_report_in_each_format(agent_client, reported):
    url = f"{RUNS}/{reported}/report"

    report = agent_client.get(url).json()
    markdown = agent_client.get(url, params={"format": "markdown"})
    html = agent_client.get(url, params={"format": "html"})

    assert report["metadata"]["run_id"] == reported
    assert report["metadata"]["profile"] == "analyst"
    assert markdown.headers["content-type"] == "text/markdown; charset=utf-8"
    assert markdown.text.startswith("# Analysis report\n")
    assert html.headers["content-type"] == "text/html; charset=utf-8"
    assert html.text.startswith("<!doctype html>")
    for response, extension in ((markdown, "md"), (html, "html")):
        assert response.headers["content-disposition"] == (
            f'attachment; filename="report-{reported}-analyst.{extension}"'
        )
    assert agent_client.get(url, params={"format": "pdf"}).status_code == 422


def test_other_profiles_are_made_once_without_a_model(agent_client, reported, fake_llm):
    url = f"{RUNS}/{reported}/report"
    calls = len(fake_llm.sql_calls) + len(fake_llm.plan_calls)
    executive = {"profile": "executive"}
    missing = agent_client.get(url, params=executive)
    assert (missing.status_code, missing.json()["code"]) == (404, "report_not_found")

    first = agent_client.post(url)
    second = agent_client.post(url, params=executive)

    assert (first.status_code, second.status_code) == (201, 200)
    assert (
        first.json() == second.json() == agent_client.get(url, params=executive).json()
    )
    keys = [s["key"] for s in first.json()["sections"]]
    assert keys == ["summary", "findings", "recommendations"]
    assert len(fake_llm.sql_calls) + len(fake_llm.plan_calls) == calls
    assert fake_llm.narrate_calls == []


def test_no_report_before_a_run_completes(agent_client, agent_settings):
    worker_mode(agent_settings)
    url = f"{RUNS}/{agent_client.post(RUNS, json=OBJECTIVE).json()['id']}/report"

    for response in (agent_client.get(url), agent_client.post(url)):
        assert response.status_code == 404
        assert response.json()["code"] == "report_not_found"


def test_reports_of_other_clients_do_not_exist(agent_app, agent_client, reported):
    as_client(agent_app, "intruder")
    url = f"{RUNS}/{reported}/report"

    for response in (agent_client.get(url), agent_client.post(url)):
        assert response.status_code == 404
        assert response.json()["code"] == "run_not_found"
