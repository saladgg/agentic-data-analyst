"""
The run worker (agent backlog RUN-3, decision D-4).

    python -m agentic_data_analyst.agent.worker

Leases queued runs from the agent store and executes them on
``AGENT_WORKER_CONCURRENCY`` threads. While a run executes, a heartbeat
thread renews its lease every third of ``AGENT_LEASE_SECONDS``; a worker
that dies stops renewing, and another worker resumes the run from its last
completed step once the lease expires.

SIGTERM or SIGINT stops claiming, lets each run finish its current step,
and gives the unfinished runs back. ``AGENT_WORKER_LIVENESS_FILE`` is
touched on every poll, for a container health check.

A run waiting for a person holds no worker. Each poll also cancels the
runs that waited longer than ``AGENT_INPUT_TTL_SECONDS``. Every hour it
deletes the runs past ``AGENT_RUN_RETENTION_DAYS``, if that is set.

With ``AGENT_EXECUTION=inline`` the API process uses the same class to run
each submitted run once it has responded (``run_inline``).
"""

import logging
import os
import signal
import socket
import sys
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from agentic_data_analyst.agent.models import Run
from agentic_data_analyst.agent.oversight import expire_waits
from agentic_data_analyst.agent.runner import RunRunner
from agentic_data_analyst.agent.store import PURGE_BATCH
from agentic_data_analyst.core import metrics
from agentic_data_analyst.core.config import Settings

if TYPE_CHECKING:  # pragma: no cover
    from agentic_data_analyst.agent.service import AgentServices

logger = logging.getLogger(__name__)
PURGE_INTERVAL_SECONDS = 3600.0


def worker_owner(kind: str) -> str:
    """A lease owner id unique to this process: kind:host:pid:random."""
    return f"{kind}:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class Worker:
    def __init__(
        self,
        runner: RunRunner,
        cfg: Settings,
        *,
        liveness_file: Path | None = None,
    ) -> None:
        self.runner = runner
        self.store = runner.store
        self.cfg = cfg
        self.liveness_file = liveness_file
        self.stop = threading.Event()
        self.heartbeat_interval = cfg.agent_lease_seconds / 3
        self._next_purge = time.monotonic()

    @property
    def owner(self) -> str:
        return self.runner.owner

    def run_claimed(self, run: Run) -> Run:
        """Executes a run this worker has leased, renewing the lease meanwhile."""
        done = threading.Event()
        beat = threading.Thread(
            target=self._heartbeat,
            args=(run, done),
            name=f"lease-{run.id[:8]}",
            daemon=True,
        )
        beat.start()
        try:
            result = self.runner.execute(run, self.stop)
        finally:
            done.set()
            beat.join()
        if not result.is_terminal:
            self.store.release(result, self.owner)
        return result

    def _heartbeat(self, run: Run, done: threading.Event) -> None:
        while not done.wait(self.heartbeat_interval):
            try:
                held = self.store.heartbeat(run, self.owner)
            except Exception:
                logger.warning("Lease renewal failed; retrying", exc_info=True)
                continue
            if not held:
                logger.warning("Lost the lease on run %s", run.id)
                return

    def run_inline(self, run_id: str) -> Run | None:
        """Claims and executes one run (AGENT_EXECUTION=inline)."""
        run = self.store.claim(self.owner, run_id=run_id)
        return self.run_claimed(run) if run is not None else None

    def run_once(self) -> bool:
        """Claims and executes the next run, if any. True when one ran."""
        run = self.store.claim(self.owner)
        if run is None:
            return False
        self.run_claimed(run)
        return True

    def serve(self) -> None:
        """Polls for runs until ``stop`` is set, then drains the pool."""
        concurrency = self.cfg.agent_worker_concurrency
        poll = self.cfg.agent_poll_interval_seconds
        slots = threading.BoundedSemaphore(concurrency)
        logger.info("Worker %s serving (concurrency %d)", self.owner, concurrency)
        with ThreadPoolExecutor(concurrency, thread_name_prefix="run") as pool:
            while not self.stop.is_set():
                self._touch_liveness()
                self._expire_waits()
                self._purge()
                if not slots.acquire(timeout=poll):
                    continue
                try:
                    run = self.store.claim(self.owner)
                except Exception:
                    logger.warning("Claiming a run failed", exc_info=True)
                    run = None
                if run is None:
                    slots.release()
                    self.stop.wait(poll)
                    continue
                pool.submit(self._run_and_release_slot, run, slots)
        logger.info("Worker %s stopped", self.owner)

    def _run_and_release_slot(
        self, run: Run, slots: threading.BoundedSemaphore
    ) -> None:
        try:
            self.run_claimed(run)
        except Exception:
            logger.exception("Run %s crashed the worker thread", run.id)
        finally:
            slots.release()

    def _expire_waits(self) -> None:
        try:
            expire_waits(self.store)
        except Exception:
            logger.warning("Ending expired waits failed", exc_info=True)

    def _purge(self) -> None:
        """
        Deletes runs past retention: one batch per poll while there are
        more, then nothing for an hour.
        """
        days = self.cfg.agent_run_retention_days
        if days == 0 or time.monotonic() < self._next_purge:
            return
        self._next_purge = time.monotonic() + PURGE_INTERVAL_SECONDS
        try:
            purged = self.store.purge_finished(
                self.store.clock() - timedelta(days=days)
            )
        except Exception:
            logger.warning("Deleting old runs failed", exc_info=True)
            return
        if purged:
            logger.info("Deleted %d runs older than %d days", purged, days)
            metrics.agent_runs_deleted.add(purged, {"reason": "retention"})
        if purged == PURGE_BATCH:
            self._next_purge = time.monotonic()

    def _touch_liveness(self) -> None:
        if self.liveness_file is not None:
            self.liveness_file.touch()


def install_signal_handlers(
    stop: threading.Event,
    register: Callable[[int, Any], Any] = signal.signal,
) -> None:
    def handle(signum: int, _frame: object) -> None:
        logger.info("Signal %d: finishing current steps, then stopping", signum)
        stop.set()

    for signum in (signal.SIGTERM, signal.SIGINT):
        register(signum, handle)


def main(
    cfg: Settings | None = None,
    resources_factory: Callable[[Settings], Any] | None = None,
) -> int:
    """The worker process; returns its exit code.

    With runs disabled it exits 0 at once: compose restarts the worker
    only on failure, so a disabled worker simply stays down (D-10).
    """
    from agentic_data_analyst.agent.service import assert_agent_role_is_safe
    from agentic_data_analyst.core.config import get_settings
    from agentic_data_analyst.core.logging_config import setup_logging
    from agentic_data_analyst.core.startup_checks import run_startup_checks
    from agentic_data_analyst.core.telemetry import flush_telemetry, setup_telemetry
    from agentic_data_analyst.db.session import assert_database_role_is_safe
    from agentic_data_analyst.resources import build_resources

    cfg = cfg or get_settings()
    setup_logging(cfg)
    if not cfg.agent_enabled:
        logger.warning("AGENT_ENABLED is false: the worker has nothing to do.")
        return 0
    run_startup_checks(cfg)
    resources = (resources_factory or build_resources)(cfg)
    try:
        agent = cast("AgentServices", resources.agent)
        assert_database_role_is_safe(resources.engine, cfg.env)
        assert_agent_role_is_safe(agent.engine, cfg)
        setup_telemetry(cfg, resources.engine)
        install_signal_handlers(agent.worker.stop)
        agent.worker.serve()
        flush_telemetry()
    finally:
        resources.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
