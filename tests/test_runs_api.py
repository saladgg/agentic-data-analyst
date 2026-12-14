"""
The run API (agent backlog RUN-7): submit, poll, steps, events, cancel,
idempotency, limits, and client isolation on every route (invariant I-3).
Runs execute inline (TestClient waits for the background task).
"""

import uuid

import pytest
from ai_bi_analytics.api.deps import verify_api_key
from ai_bi_analytics.core.security import Principal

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
    assert run["usage"] == {
        "input_tokens": 10,
        "output_tokens": 5,
        "ask_data_calls": 1,
        "steps_completed": 1,
    }
    assert run["plan"] == [
        {"id": "s1", "tool": "ask_data", "input": {"question": OBJECTIVE["objective"]}}
    ]

    (step,) = agent_client.get(f"{RUNS}/{run_id}/steps").json()["steps"]
    assert step["status"] == "completed" and step["error"] is None
    assert step["output"]["sql"].startswith("SELECT")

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


def test_failed_run_reports_its_error(agent_client, fake_llm):
    fake_llm.sql = "SELECT * FROM secret_table"

    run_id = agent_client.post(RUNS, json=OBJECTIVE).json()["id"]

    run = agent_client.get(f"{RUNS}/{run_id}").json()
    assert run["status"] == "failed"
    assert run["error"]["code"] == "tool_failed"
    (step,) = agent_client.get(f"{RUNS}/{run_id}/steps").json()["steps"]
    assert step["error"]["code"] == "unsafe_sql"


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
    from ai_bi_analytics.services.budget import SpendBudget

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


@pytest.mark.parametrize(
    "method, suffix",
    [("get", ""), ("get", "/steps"), ("get", "/events"), ("post", "/cancel")],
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
