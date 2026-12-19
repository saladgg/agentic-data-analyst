"""
The MCP server over streamable HTTP, at /mcp in the API (MCP_ENABLED).

Stateless, with JSON responses: every request is authenticated on its own,
by ``x-api-key`` against the same key store as the API, so any replica can
serve any request. The API's middleware (request ids, body limit, security
headers) applies as to any route.

The SDK's Host-header check is off. It defends a server on localhost
against DNS rebinding, where a page in the browser reaches it with no
credentials; here every request must carry an API key, which a page can't
send without passing CORS (off unless CORS_ORIGINS lists it). Behind a
proxy, the check would refuse the public host name.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from agentic_data_analyst.core.request_context import error_body
from agentic_data_analyst.core.security import ApiKeyStore, Principal

PATH = "/mcp"
_PRINCIPAL = "aibi_principal"


def request_principal(ctx: Context) -> Principal:
    """Who sent the HTTP request a tool call came in."""
    request = ctx.request_context.request
    principal = getattr(getattr(request, "state", None), _PRINCIPAL, None)
    if not isinstance(principal, Principal):
        # McpEndpoint sets it on every request; nothing else reaches a tool.
        raise ToolError("unauthorized: Invalid or missing API key.")
    return principal


class McpEndpoint:
    """An ASGI app: authenticates, then hands the request to the SDK."""

    def __init__(self, server: MCPServer, keys: ApiKeyStore) -> None:
        self.server = server
        self.keys = keys

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        principal = self.keys.authenticate(Headers(scope=scope).get("x-api-key"))
        if principal is None:
            response = JSONResponse(
                error_body("unauthorized", "Invalid or missing API key"),
                status_code=401,
                headers={"WWW-Authenticate": "APIKey"},
            )
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})[_PRINCIPAL] = principal
        await self.server.session_manager.handle_request(scope, receive, send)


@asynccontextmanager
async def serving(server: MCPServer) -> AsyncIterator[None]:
    """
    For the app's lifespan. A session manager runs once, so each start (a
    test client, a reload) builds a new one.
    """
    server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    async with server.session_manager.run():
        yield
