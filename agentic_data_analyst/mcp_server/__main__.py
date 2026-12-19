"""
The MCP server over stdio, for a local MCP client (Claude Desktop, Claude
Code) that starts it as a process:

    MCP_API_KEY=<a client's key> python -m agentic_data_analyst.mcp_server

It acts as the client whose key MCP_API_KEY is, with that client's scope,
rate limit and budgets, and connects to the databases, Redis and the model
as the API does. stdout carries the protocol; logs go to stderr.
"""

import logging
import sys
from collections.abc import Callable
from typing import Any

import anyio

from agentic_data_analyst.api.deps import build_key_store
from agentic_data_analyst.core.config import Settings

logger = logging.getLogger(__name__)


def main(
    cfg: Settings | None = None,
    resources_factory: Callable[[Settings], Any] | None = None,
    serve: Callable[[Any], None] | None = None,
) -> int:
    """
    Returns the exit code: 2 without a valid MCP_API_KEY.

    Args:
        serve: Runs the server; stdio unless a test passes another.
    """
    from agentic_data_analyst.core.config import get_settings
    from agentic_data_analyst.core.logging_config import setup_logging
    from agentic_data_analyst.core.startup_checks import run_startup_checks
    from agentic_data_analyst.core.telemetry import flush_telemetry, setup_telemetry
    from agentic_data_analyst.db.session import assert_database_role_is_safe
    from agentic_data_analyst.mcp_server.server import build_mcp_server
    from agentic_data_analyst.resources import build_resources

    cfg = cfg or get_settings()
    setup_logging(cfg)
    key = cfg.mcp_api_key.get_secret_value() if cfg.mcp_api_key else None
    principal = build_key_store(cfg).authenticate(key)
    if principal is None:
        logger.error("MCP_API_KEY must be one of the API's client keys.")
        return 2
    run_startup_checks(cfg)
    resources = (resources_factory or build_resources)(cfg)
    try:
        assert_database_role_is_safe(resources.engine, cfg.env)
        if resources.agent is not None:
            from agentic_data_analyst.agent.service import assert_agent_role_is_safe

            assert_agent_role_is_safe(resources.agent.engine, cfg)
        setup_telemetry(cfg, resources.engine)
        server = build_mcp_server(cfg, lambda: resources, lambda _ctx: principal)
        logger.info("MCP server on stdio, as client %s", principal.client_id)
        (serve or (lambda s: anyio.run(s.run_stdio_async)))(server)
        flush_telemetry()
    finally:
        resources.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
