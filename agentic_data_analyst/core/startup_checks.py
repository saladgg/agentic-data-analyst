"""
Configuration checks run once at startup, in ``lifespan``.

Development keeps working with permissive defaults; any other ``ENV``
fails fast on settings that would be unsafe in a shared deployment.
"""

import logging

from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.core.security import MIN_KEY_LENGTH, PLACEHOLDER_KEYS

logger = logging.getLogger(__name__)

DEVELOPMENT_ENV = "development"


class UnsafeConfigurationError(RuntimeError):
    """A setting is unsafe outside development."""


def check_query_scope(cfg: Settings) -> None:
    """
    Audit SEC-7: without an allowlist every table in the schema is shown to
    a third-party LLM and is queryable, so an explicit list is required
    outside development.
    """
    if cfg.queryable_tables:
        return
    message = (
        "QUERYABLE_TABLES is empty: every table in schema "
        f"'{cfg.queryable_schema}' is exposed to the LLM and queryable."
    )
    if cfg.env != DEVELOPMENT_ENV:
        raise UnsafeConfigurationError(message + " Set it explicitly.")
    logger.warning("%s Allowed only because ENV=%s.", message, cfg.env)


def check_api_keys(cfg: Settings) -> None:
    """
    Audit SEC-8: a short or placeholder legacy API_KEY (e.g. the
    ``change-me`` from .env.example) is refused outside development.
    API_KEYS entries are hashes of generated keys, validated on load.
    """
    if cfg.api_key is None:
        return
    key = cfg.api_key.get_secret_value()
    problems = []
    if key.lower() in PLACEHOLDER_KEYS:
        problems.append("is a placeholder")
    if len(key) < MIN_KEY_LENGTH:
        problems.append(f"is shorter than {MIN_KEY_LENGTH} characters")
    if not problems:
        return
    message = f"API_KEY {' and '.join(problems)}."
    if cfg.env != DEVELOPMENT_ENV:
        raise UnsafeConfigurationError(
            message
            + " Generate keys with `python -m agentic_data_analyst.core.security"
            " <client_id>` and use API_KEYS."
        )
    logger.warning("%s Allowed only because ENV=%s.", message, cfg.env)


def check_llm_configured(cfg: Settings) -> None:
    """
    Without a provider key every query fails. Development starts anyway
    (health checks and local work don't need one); elsewhere that is a
    misconfiguration worth refusing to boot over.
    """
    if cfg.llm_provider != "openai":
        return
    if cfg.openai_api_key is not None and cfg.openai_api_key.get_secret_value():
        return
    message = "OPENAI_API_KEY is not set: every query will fail."
    if cfg.env != DEVELOPMENT_ENV:
        raise UnsafeConfigurationError(message)
    logger.warning("%s Allowed only because ENV=%s.", message, cfg.env)


MIN_CURSOR_SECRET_LENGTH = 32


def check_operational_settings(cfg: Settings) -> None:
    """
    Settings that work but degrade outside development: a per-process
    cursor key breaks pagination across replicas and restarts, and no audit
    log means no record of who asked what (audit FEAT-1, FEAT-4).
    """
    secret = cfg.cursor_secret.get_secret_value() if cfg.cursor_secret else None
    if secret is not None and len(secret) < MIN_CURSOR_SECRET_LENGTH:
        raise UnsafeConfigurationError(
            f"CURSOR_SECRET must be at least {MIN_CURSOR_SECRET_LENGTH} characters."
        )
    if cfg.env == DEVELOPMENT_ENV:
        return
    if secret is None:
        logger.warning(
            "CURSOR_SECRET is not set: pagination cursors only work on the "
            "replica that issued them, until it restarts."
        )
    if not cfg.audit_database_url:
        logger.warning("AUDIT_DATABASE_URL is not set: queries are not audited.")


def check_agent_settings(cfg: Settings) -> None:
    """
    Inline runs execute in the API process: a restart loses them until a
    worker exists to resume them, and long runs hold API threads. Fine for
    development, refused elsewhere (agent decision D-4).
    """
    if not cfg.agent_enabled or cfg.agent_execution != "inline":
        return
    message = "AGENT_EXECUTION=inline runs analyses inside the API process."
    if cfg.env != DEVELOPMENT_ENV:
        raise UnsafeConfigurationError(
            message + " Run `python -m agentic_data_analyst.agent.worker` and use "
            "AGENT_EXECUTION=worker."
        )
    logger.warning("%s Allowed only because ENV=%s.", message, cfg.env)


def run_startup_checks(cfg: Settings) -> None:
    check_query_scope(cfg)
    check_api_keys(cfg)
    check_llm_configured(cfg)
    check_operational_settings(cfg)
    check_agent_settings(cfg)
