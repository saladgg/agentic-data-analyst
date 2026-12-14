"""
Process-wide clients (audit ARCH-2, PERF-2).

The database engine, Redis client and LLM client (each with its own
connection pool) are built once, in the app's lifespan, from the app's
``Settings``, and closed on shutdown. Nothing connects at import time.
Request handlers reach them through the dependencies in ``api/deps.py``.
"""

import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import redis
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from ai_bi_analytics.core.config import Settings
from ai_bi_analytics.core.redis_client import build_redis_client
from ai_bi_analytics.db.session import build_engine, build_session_factory
from ai_bi_analytics.services.access_policy import AccessPolicy
from ai_bi_analytics.services.audit import AuditLog, build_audit_log
from ai_bi_analytics.services.cursors import CursorSigner
from ai_bi_analytics.services.llm_client import LLMClient, build_provider
from ai_bi_analytics.services.schema_loader import SchemaProvider
from ai_bi_analytics.services.semantic_context import SemanticContext

if TYPE_CHECKING:  # pragma: no cover
    from ai_bi_analytics.agent.service import AgentServices

logger = logging.getLogger(__name__)


@dataclass
class Resources:
    engine: Engine
    session_factory: sessionmaker[Session]
    redis: redis.Redis
    llm: LLMClient
    schema: SchemaProvider
    context: SemanticContext = field(default_factory=SemanticContext)
    cursors: CursorSigner | None = None
    audit: AuditLog | None = None
    access: AccessPolicy | None = None
    # Analysis runs: the agent store, runner and worker (AGENT_ENABLED).
    agent: "AgentServices | None" = None

    def close(self) -> None:
        """
        Closes pooled connections so Postgres, Redis and the LLM API see
        clean disconnects rather than dropped sockets (audit OPS-3). One
        failure doesn't stop the others closing.
        """
        closers: list[tuple[str, Callable[[], object]]] = [
            ("agent", self.agent.close if self.agent else lambda: None),
            ("llm", self.llm.close),
            ("audit", self.audit.close if self.audit else lambda: None),
            ("redis", self.redis.close),
            ("database", self.engine.dispose),
        ]
        for name, close in closers:
            try:
                close()
            except Exception:
                logger.warning("Closing the %s client failed", name, exc_info=True)


ResourcesFactory = Callable[[Settings], Resources]


def build_cursor_signer(cfg: Settings) -> CursorSigner:
    if cfg.cursor_secret is not None:
        secret = cfg.cursor_secret.get_secret_value().encode()
    else:
        # Fine for one process; cursors break across restarts and replicas.
        secret = secrets.token_bytes(32)
    return CursorSigner(secret, cfg.cursor_ttl_seconds)


def build_resources(cfg: Settings) -> Resources:
    engine = build_engine(cfg)
    resources = Resources(
        engine=engine,
        session_factory=build_session_factory(engine),
        redis=build_redis_client(str(cfg.redis_url), cfg.redis_socket_timeout_seconds),
        llm=LLMClient(build_provider(cfg), cfg),
        schema=SchemaProvider(cfg),
        context=SemanticContext.load(cfg.semantic_context_file),
        cursors=build_cursor_signer(cfg),
        audit=build_audit_log(cfg),
        access=AccessPolicy.load(cfg.access_policy_file),
    )
    if cfg.agent_enabled:
        from ai_bi_analytics.agent.service import build_agent_services

        resources.agent = build_agent_services(cfg, resources)
    return resources
