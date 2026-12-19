"""
Analysis runs under load (agent backlog RELY-6); start it with
``make load-test``.

The API and the worker run as their own processes, as deployed, on a real
Postgres and Redis. The model is a stub HTTP server that the OpenAI SDK
talks to, with a fixed delay, so a run costs nothing and takes about as long
as a real one would spend waiting.

Three measurements:

1. the API's response times with no run going on;
2. the same while every client's runs execute, and how those runs end;
3. cancelling runs while others execute: how long until each has ended, and
   that a cancelled run makes no further model call.

Exits 1 when a run ends badly, a cancelled run carries on, or the API's p95
under load is over ``--max-slowdown`` times the quiet one (and over a floor
below which the ratio is noise).
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count, cycle, islice
from typing import Any

import httpx2 as httpx
from agentic_data_analyst.agent import migrate
from agentic_data_analyst.core.security import generate_api_key, hash_api_key
from evals import dataset
from evals.regression import percentile
from sqlalchemy import create_engine, text

SHOP = "aibi_load"
TERMINAL = {"completed", "failed", "cancelled"}
NONCE = re.compile(r"load-[0-9a-f]{8}")
NOISE_SECONDS = 0.1
SQL = """
SELECT c.country, SUM(i.quantity * i.unit_price) AS revenue
FROM orders o
JOIN customers c ON c.id = o.customer_id
JOIN order_items i ON i.order_id = o.id
GROUP BY c.country
ORDER BY revenue DESC
"""


class StubModel:
    """An OpenAI-compatible server; remembers when each run called it."""

    def __init__(self, delay: float, steps: int) -> None:
        self.delay, self.steps = delay, steps
        self.calls: dict[str, list[float]] = {}
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                size = int(self.headers["Content-Length"])
                body = stub.answer(json.loads(self.rfile.read(size)))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def answer(self, request: dict[str, Any]) -> bytes:
        prompt = json.dumps(request["messages"])
        nonces = NONCE.findall(prompt)
        # The question or objective is last in every prompt.
        nonce = nonces[-1] if nonces else "none"
        self.calls.setdefault(nonce, []).append(time.monotonic())
        time.sleep(self.delay)
        task = request.get("response_format", {}).get("json_schema", {}).get("name")
        content = {"analysis_plan": self._plan, "sql_query": self._sql}.get(
            task, lambda _: "Not needed."
        )(nonce)
        return json.dumps(
            {
                "id": "stub",
                "object": "chat.completion",
                "created": 0,
                "model": request["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {
                    "prompt_tokens": 800,
                    "completion_tokens": 200,
                    "total_tokens": 1000,
                },
            }
        ).encode()

    def _plan(self, nonce: str) -> str:
        expects = {"period": None, "segment": None, "measure": None}
        # A different question each time, so nothing comes from the cache.
        steps = [
            {
                "id": f"s{n}",
                "tool": "ask_data",
                "question": f"Revenue by country, part {n} ({nonce})?",
                "expects": expects,
                "depends_on": [],
            }
            for n in range(1, self.steps + 1)
        ]
        return json.dumps({"steps": steps})

    def _sql(self, _nonce: str) -> str:
        return json.dumps({"sql": SQL, "tables_used": [], "assumptions": []})


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def nonce() -> str:
    return f"load-{uuid.uuid4().hex[:8]}"


def settings_env(args: argparse.Namespace, keys: dict[str, str], model: str) -> dict:
    return {
        "PATH": os.environ["PATH"],
        "SKIP_DOTENV": "1",
        "ENV": "development",
        "LOG_LEVEL": "WARNING",
        "API_KEYS": ",".join(f"{c}:{hash_api_key(k)}" for c, k in keys.items()),
        "DATABASE_URL": os.environ["TEST_POSTGRES_READONLY_URL"],
        "AUDIT_DATABASE_URL": os.environ["TEST_POSTGRES_AUDIT_URL"],
        "REDIS_URL": os.environ["LOAD_REDIS_URL"],
        "QUERYABLE_SCHEMA": SHOP,
        "QUERYABLE_TABLES": "customers,products,orders,order_items",
        "DB_POOL_SIZE": str(args.pool_size),
        "DB_MAX_OVERFLOW": str(args.max_overflow),
        "RATE_LIMIT_REQUESTS": "1000000",
        "OPENAI_API_KEY": "stub",
        "OPENAI_BASE_URL": model,
        "AGENT_ENABLED": "true",
        "AGENT_DATABASE_URL": os.environ["TEST_POSTGRES_AGENT_URL"],
        "AGENT_WORKER_CONCURRENCY": str(args.concurrency),
        "AGENT_MAX_ACTIVE_RUNS_PER_CLIENT": "100",
        # From the caller, to look at the metrics of a run.
        **{k: v for k, v in os.environ.items() if k.startswith(("OTEL_", "LLM_"))},
    }


@contextmanager
def processes(env: dict[str, str], port: int) -> Iterator[None]:
    commands = [
        [sys.executable, "-m", "uvicorn", "agentic_data_analyst.main:create_app"]
        + ["--factory", "--port", str(port), "--log-level", "warning"],
        [sys.executable, "-m", "agentic_data_analyst.agent.worker"],
    ]
    started = [subprocess.Popen(c, env=env) for c in commands]  # noqa: S603
    try:
        yield
        dead = [p.args for p in started if p.poll() is not None]
        if dead:
            raise RuntimeError(f"stopped during the test: {dead}")
    finally:
        for process in started:
            process.terminate()
        for process in started:
            process.wait(timeout=60)


class Client:
    def __init__(self, base_url: str, key: str) -> None:
        self.http = httpx.Client(
            base_url=f"{base_url}/api/v1", headers={"X-API-Key": key}, timeout=60
        )

    def submit(self) -> tuple[str, str]:
        tag = nonce()
        objective = f"How is revenue spread over countries ({tag})?"
        response = self.http.post("/runs", json={"objective": objective})
        response.raise_for_status()
        return response.json()["id"], tag

    def ask(self) -> httpx.Response:
        question = f"Revenue by country ({nonce()})?"
        return self.http.post("/query", json={"question": question})

    def run(self, run_id: str) -> dict[str, Any]:
        response = self.http.get(f"/runs/{run_id}")
        response.raise_for_status()
        return response.json()

    def wait(self, run_id: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while (run := self.run(run_id))["status"] not in TERMINAL:
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {run_id} is still {run['status']}")
            time.sleep(0.2)
        return run


def probe(clients: list[Client], until: Callable[[], bool]) -> dict[str, Any]:
    """Each client reads its runs and asks questions until told to stop."""
    reads: list[float] = []
    queries: list[float] = []
    statuses: Counter[int] = Counter()

    def timed(into: list[float], send: Callable[[], httpx.Response]) -> None:
        started = time.perf_counter()
        statuses[send().status_code] += 1
        into.append(time.perf_counter() - started)

    def browse(client: Client) -> None:
        for n in count():
            if until():
                return
            timed(reads, lambda: client.http.get("/runs"))
            if n % 10 == 0:
                timed(queries, client.ask)
            time.sleep(0.05)

    with ThreadPoolExecutor(len(clients)) as pool:
        for outcome in [pool.submit(browse, c) for c in clients]:
            outcome.result()

    def times(values: list[float]) -> dict[str, float | int | None]:
        p50, p95 = (percentile(values, q) for q in (0.5, 0.95))
        return {
            "requests": len(values),
            "p50_ms": round(1000 * (p50 or 0)),
            "p95_ms": round(1000 * (p95 or 0)),
        }

    return {
        "list_runs": times(reads),
        "query": times(queries),
        "statuses": dict(statuses),
    }


def submit_all(clients: list[Client], runs: int) -> list[tuple[Client, str, str]]:
    """Client, run id and tag of each run; the clients take turns."""
    return [(c, *c.submit()) for c in islice(cycle(clients), runs)]


def outcome(run: dict[str, Any]) -> str:
    """``completed``, or ``failed:deadline_exceeded``."""
    error = run.get("error") or {}
    return ":".join(filter(None, (run["status"], error.get("code"))))


def under_load(clients: list[Client], runs: int) -> dict[str, Any]:
    started = time.monotonic()
    submitted = submit_all(clients, runs)
    with ThreadPoolExecutor(runs) as pool:
        waiting = [pool.submit(c.wait, run_id, 600) for c, run_id, _ in submitted]
        times = probe(clients, lambda: all(w.done() for w in waiting))
        ended = [w.result() for w in waiting]
    return {
        "http": times,
        "wall_seconds": round(time.monotonic() - started, 1),
        "outcomes": dict(
            Counter(
                ":".join(
                    filter(None, (r["status"], (r.get("error") or {}).get("code")))
                )
                for r in ended
            )
        ),
    }


def cancelling(
    clients: list[Client], model: StubModel, runs: int, concurrency: int
) -> dict[str, Any]:
    """
    Cancels every other run once the worker is busy: some are executing,
    some still queued.
    """
    submitted = submit_all(clients, runs)
    busy = min(concurrency, runs)
    while sum(tag in model.calls for _, _, tag in submitted) < busy:
        time.sleep(0.05)
    time.sleep(1.5 * model.delay)  # into the steps

    def cancel(item: tuple[Client, str, str]) -> tuple[float, float]:
        """When the cancel was accepted, and how long until the run ended."""
        client, run_id, _ = item
        asked = time.monotonic()
        client.http.post(f"/runs/{run_id}/cancel").raise_for_status()
        accepted = time.monotonic()
        ended = client.wait(run_id, 60)
        if ended["status"] != "cancelled":
            raise RuntimeError(f"cancelled run {run_id} ended as {ended['status']}")
        return accepted, time.monotonic() - asked

    chosen = submitted[::2]
    with ThreadPoolExecutor(len(chosen)) as pool:
        cancels = list(pool.map(cancel, chosen))
    waits = [seconds for _, seconds in cancels]
    others = Counter(c.wait(i, 600)["status"] for c, i, _ in submitted[1::2])
    # By now every other run has ended, so a late call would have shown. One
    # under way when the cancel arrived started before it, and may finish.
    late = sum(
        at > accepted
        for (_, _, tag), (accepted, _) in zip(chosen, cancels, strict=True)
        for at in model.calls.get(tag, [])
    )
    return {
        "cancelled": len(waits),
        "p50_seconds": round(percentile(waits, 0.5) or 0, 2),
        "max_seconds": round(max(waits), 2),
        "model_calls_after_cancel": late,
        "others": dict(others),
    }


def database_state(run_count: int) -> dict[str, Any]:
    """What must hold in the database afterwards, whatever the timing."""
    engine = create_engine(os.environ["TEST_POSTGRES_OWNER_URL"])
    queries = {
        "steps_run_twice": "SELECT count(*) - count(DISTINCT (run_id, step_id)) "
        "FROM audit.query_log WHERE run_id IS NOT NULL",
        "duplicate_evidence": "SELECT count(*) - count(DISTINCT (run_id, step_id)) "
        "FROM agent.evidence",
        "lease_expiries": "SELECT coalesce(sum(lease_expiries), 0) FROM agent.runs",
        "unfinished": "SELECT count(*) FROM agent.runs WHERE finished_at IS NULL",
        "runs": "SELECT count(*) FROM agent.runs",
    }
    with engine.connect() as conn:
        found = {k: int(conn.execute(text(q)).scalar_one()) for k, q in queries.items()}
    engine.dispose()
    if found.pop("runs") != run_count:
        raise RuntimeError("runs are missing from the database")
    return found


def problems(report: dict[str, Any], args: argparse.Namespace) -> list[str]:
    found = []
    if report["load"]["outcomes"] != {"completed": args.runs}:
        found.append(f"runs ended as {report['load']['outcomes']}")
    for part in ("quiet", "load"):
        http = report[part]["http"] if part == "load" else report[part]
        if set(http["statuses"]) != {200}:
            found.append(f"{part}: HTTP statuses {http['statuses']}")
    for kind in ("list_runs", "query"):
        before = report["quiet"][kind]["p95_ms"]
        after = report["load"]["http"][kind]["p95_ms"]
        if after > args.max_slowdown * before and after - before > 1000 * NOISE_SECONDS:
            found.append(f"{kind} p95 went from {before} ms to {after} ms")
    if report["cancel"]["model_calls_after_cancel"]:
        found.append("a cancelled run called the model again")
    if set(report["cancel"]["others"]) != {"completed"}:
        found.append(f"uncancelled runs ended as {report['cancel']['others']}")
    found += [f"{k}: {v}" for k, v in report["database"].items() if v]
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--concurrency", type=int, default=4, help="of the worker")
    parser.add_argument("--pool-size", type=int, default=5)
    parser.add_argument("--max-overflow", type=int, default=10)
    parser.add_argument("--model-seconds", type=float, default=1.0)
    parser.add_argument("--steps", type=int, default=3, help="per run")
    parser.add_argument("--quiet-seconds", type=float, default=15)
    parser.add_argument("--max-slowdown", type=float, default=1.5)
    args = parser.parse_args()

    owner = create_engine(os.environ["TEST_POSTGRES_OWNER_URL"])
    dataset.seed(owner, SHOP)
    with owner.begin() as conn:
        conn.execute(text(f"GRANT USAGE ON SCHEMA {SHOP} TO ai_bi_readonly"))
        conn.execute(
            text(f"GRANT SELECT ON ALL TABLES IN SCHEMA {SHOP} TO ai_bi_readonly")
        )
    migrate.upgrade(owner, "agent")
    owner.dispose()

    keys = {f"client-{n}": generate_api_key() for n in range(1, args.clients + 1)}
    model = StubModel(args.model_seconds, args.steps)
    port = free_port()
    with processes(settings_env(args, keys, model.url), port):
        base_url = f"http://127.0.0.1:{port}"
        clients = [Client(base_url, key) for key in keys.values()]
        for _ in range(100):
            try:
                if httpx.get(f"{base_url}/api/health/ready").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.2)
        else:
            raise RuntimeError("the API never became ready")
        until = time.monotonic() + args.quiet_seconds
        report: dict[str, Any] = {
            "settings": vars(args),
            "quiet": probe(clients, lambda: time.monotonic() > until),
            "load": under_load(clients, args.runs),
            "cancel": cancelling(clients, model, args.runs, args.concurrency),
        }
    report["database"] = database_state(2 * args.runs)
    report["problems"] = problems(report, args)
    print(json.dumps(report, indent=2))  # noqa: T201
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
