"""
The run worker (agent backlog RUN-3): claiming, heartbeats, graceful
stop, the serve loop, signals and the process entry point.
"""

import signal
import threading
import time
from datetime import date

from agentic_data_analyst.agent.models import RunStatus
from agentic_data_analyst.agent.store import NewRun
from agentic_data_analyst.agent.worker import (
    install_signal_handlers,
    main,
    worker_owner,
)


def queue(agent, objective="Which products do we sell?"):
    run, _ = agent.store.create_run(
        NewRun("acme", objective, date(2025, 12, 31)), max_active=10
    )
    return run


def slow_down(agent, seconds):
    execute = agent.runner.execute

    def slow(run, stop=None):
        time.sleep(seconds)
        return execute(run, stop)

    agent.runner.execute = slow


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_worker_owner_is_unique_per_call():
    owner = worker_owner("worker")

    assert owner.startswith("worker:") and owner.count(":") == 3
    assert owner != worker_owner("worker")


def test_run_once(agent):
    assert agent.worker.run_once() is False

    run = queue(agent)

    assert agent.worker.run_once() is True
    assert agent.store.get_run("acme", run.id).status is RunStatus.COMPLETED


def test_run_inline(agent):
    run = queue(agent)

    assert agent.worker.run_inline(run.id).status is RunStatus.COMPLETED
    assert agent.worker.run_inline(run.id) is None  # finished: nothing to claim


def test_a_stopped_worker_hands_the_run_back(agent):
    run = queue(agent)
    agent.worker.stop.set()

    result = agent.worker.run_inline(run.id)

    assert result.status is RunStatus.EXECUTING
    assert agent.store.get_run("acme", run.id).lease_owner is None


def test_heartbeats_renew_the_lease_while_a_run_executes(agent):
    worker = agent.worker
    worker.heartbeat_interval = 0.01
    slow_down(agent, 0.1)
    beats: list[bool] = []
    renew = agent.store.heartbeat

    def heartbeat(run, owner):
        if not beats:
            beats.append(False)
            raise ConnectionError("database blip")  # logged, retried
        beats.append(renew(run, owner))
        return beats[-1]

    agent.store.heartbeat = heartbeat

    worker.run_inline(queue(agent).id)

    assert beats[0] is False and True in beats[1:]


def test_heartbeat_stops_when_the_lease_is_gone(agent):
    worker = agent.worker
    worker.heartbeat_interval = 0.01
    calls: list[int] = []

    def lost(run, owner):
        calls.append(1)
        return False

    agent.store.heartbeat = lost
    done = threading.Event()
    beat = threading.Thread(target=worker._heartbeat, args=(queue(agent), done))
    beat.start()
    beat.join(timeout=2)

    assert not beat.is_alive()
    assert calls == [1]


def test_serve_executes_queued_runs_until_stopped(agent, agent_settings, tmp_path):
    agent_settings.agent_poll_interval_seconds = 0.01
    agent_settings.agent_worker_concurrency = 1
    worker = agent.worker
    worker.liveness_file = tmp_path / "alive"
    slow_down(agent, 0.05)  # keeps the only slot busy for a few polls
    first, second = queue(agent), queue(agent)
    claim = agent.store.claim
    failures = iter([ConnectionError("database blip")])

    def flaky_claim(owner, **kwargs):
        error = next(failures, None)
        if error is not None:
            raise error
        return claim(owner, **kwargs)

    agent.store.claim = flaky_claim
    serving = threading.Thread(target=worker.serve)
    serving.start()

    finished = wait_for(
        lambda: all(
            agent.store.get_run("acme", r.id).status is RunStatus.COMPLETED
            for r in (first, second)
        )
    )
    worker.stop.set()
    serving.join(timeout=5)

    assert finished and not serving.is_alive()
    assert worker.liveness_file.exists()


def test_a_crashing_run_thread_frees_its_slot(agent, agent_settings):
    agent_settings.agent_poll_interval_seconds = 0.01
    agent_settings.agent_worker_concurrency = 1
    worker = agent.worker
    crashed: list[str] = []

    def crash(run):
        crashed.append(run.id)
        if len(crashed) == 2:
            worker.stop.set()
        raise RuntimeError("bug")

    worker.run_claimed = crash
    queue(agent)
    queue(agent)

    worker.serve()

    assert len(crashed) == 2  # the second run got the freed slot


def test_signals_stop_the_worker():
    registered = {}
    stop = threading.Event()

    install_signal_handlers(
        stop, lambda signum, handler: registered.update({signum: handler})
    )
    registered[signal.SIGTERM](signal.SIGTERM, None)

    assert set(registered) == {signal.SIGTERM, signal.SIGINT}
    assert stop.is_set()


def test_main_exits_cleanly_when_runs_are_disabled(settings):
    # 0, not an error: compose restarts the worker only on failure.
    assert main(settings.model_copy(update={"agent_enabled": False})) == 0


def test_main_serves_until_stopped(agent_settings, resources, agent):
    agent.worker.stop.set()  # serve returns at once
    handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        code = main(agent_settings, lambda _cfg: resources)
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)

    assert code == 0
