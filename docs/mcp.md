# MCP server

The API's questions and analysis runs, as tools for an MCP client such as
Claude Code or Claude Desktop. The server takes no decisions of its own:
every tool calls the same operation as the HTTP route
(`api/operations.py`), as the client its API key belongs to, with that
client's scope, row filters, rate limit, budgets and audit rows.

## Connecting

There are two transports. Both act as one API client, named by its key.
Make one for the purpose with `make api-key CLIENT=<id>`, so its use shows up
under its own name in logs, metrics and the audit log.

### Over HTTP, from a running API

Set `MCP_ENABLED=true` and the API serves MCP at `/mcp`, next to `/api/v1`.
Each request carries the key in `x-api-key`, as for the API.

Claude Code:

```sh
claude mcp add --transport http data-analyst https://analyst.example.com/mcp \
  --header "x-api-key: <the client's key>"
```

Or in a project's `.mcp.json`, with the key taken from the environment:

```json
{
  "mcpServers": {
    "data-analyst": {
      "type": "http",
      "url": "https://analyst.example.com/mcp",
      "headers": { "x-api-key": "${DATA_ANALYST_KEY}" }
    }
  }
}
```

### Over stdio, as a local process

The MCP client starts `python -m agentic_data_analyst.mcp_server`, which connects
to the databases, Redis and the model provider with the same settings as
the API (`.env`, or the environment), and acts as the client whose key is
in `MCP_API_KEY`. It needs no `MCP_ENABLED`. It refuses to start without a
valid key.

Claude Code, from a checkout:

```sh
claude mcp add data-analyst -e MCP_API_KEY=<the client's key> -- \
  uv --directory /path/to/agentic-data-analyst run python -m agentic_data_analyst.mcp_server
```

Claude Desktop (`claude_desktop_config.json`; give `uv` by its full path):

```json
{
  "mcpServers": {
    "data-analyst": {
      "command": "/usr/local/bin/uv",
      "args": [
        "--directory", "/path/to/agentic-data-analyst",
        "run", "python", "-m", "agentic_data_analyst.mcp_server"
      ],
      "env": { "MCP_API_KEY": "<the client's key>" }
    }
  }
}
```

Against the compose stack, run it inside the API container, which already
has the database URLs:

```sh
claude mcp add data-analyst -- docker exec -i -e MCP_API_KEY=<key> ai_bi_api \
  .venv/bin/python -m agentic_data_analyst.mcp_server
```

## Tools

| Tool | Does | Counts against the rate limit |
| --- | --- | --- |
| `describe_scope` | The tables and columns this client may ask about, with their descriptions, and the example questions its access covers. | No |
| `ask_data` | One question, answered at once: the SQL that ran, up to `limit` rows (100 unless asked; at most `MAX_RESULT_ROWS`), and the model's assumptions. `explain` adds a written explanation, at the cost of one more model call; it is off, since the calling model can explain the rows itself. | Yes |
| `start_analysis` | Queues an analysis run for an objective, and returns at once. `as_of` and `plan_approval` as in `POST /api/v1/runs`. | Yes |
| `get_run` | A run's status, usage and error. While it waits for a person, also what it asks: its questions, or the plan with the reason it needs approval. | No |
| `answer_questions` | Answers a run in `needs_input`, one answer per question. | Yes |
| `decide_plan` | Approves (the plan runs exactly as shown) or rejects (the run is cancelled) a run in `awaiting_approval`. | Yes |
| `get_report` | A completed run's report in Markdown, `analyst` (everything) or `executive` (summary, findings, recommendations). | No |

The run tools are there only with `AGENT_ENABLED`. Runs started over MCP
are executed by the worker like any other, and can be followed in the web
app under the same client.

An error is a tool error whose text starts with the API's code, as in
`budget_exceeded: The daily LLM budget is used up. Try again tomorrow.` or
`run_not_found: No such run.` The codes are those of `docs/architecture.md`;
two are MCP's own: `invalid_input` (an argument out of bounds, named) and
`rate_limited` (with the seconds to wait).

## Limits

- **One client per connection.** A tool has no client argument. Another
  client's run is `run_not_found`, as over HTTP.
- **The same limits**: the rate limit (`RATE_LIMIT_REQUESTS`), counted per
  tool call where the matching route counts; the daily token budgets; the
  per-run limits and the cap on active runs per client.
- **Audit.** A question asked with `ask_data` is audited with
  `endpoint = 'mcp'`. A run's queries are audited as the run's
  (`endpoint = 'agent'`, with `run_id` and `step_id`), however it was
  started.
- **Not offered**: listing, cancelling and deleting runs, a run's evidence
  rows and events, and paging through a long answer. The API and the web app
  have them.
- **The HTTP transport is stateless**: no session, no server-sent events,
  one JSON response per request. Any replica can serve any request, and
  nothing is pushed to the client: poll `get_run`.

## Security assumptions

- **The key is the identity.** Whoever has it acts as that client. Give a
  model a key whose scope and row filters
  ([`ACCESS_POLICY_FILE`](../example/access_policy.toml)) fit what it should
  see, and a budget (`CLIENT_TOKEN_BUDGETS`) that fits what it may spend. A
  key in a desktop config file is as safe as that file.
- **The calling model is not trusted** any more than a person typing into
  the API. Everything it sends is bounded and validated as the API's
  requests are. It can't write SQL (`ask_data` takes a question; the guard
  and the read-only role decide what runs), name a client, or raise a
  limit. The threat model in `docs/architecture.md` applies unchanged.
- **What it reads is data.** Rows, reports and run errors go back to the
  calling model, which may then act on them. Text in the business data can
  try to steer that model; what it can do with this server is limited to
  the tools above, as this client.
- **No Host-header check over HTTP.** The SDK checks the `Host` header to
  protect servers on localhost from DNS rebinding, where a web page reaches
  them without credentials. It is off here: every request needs an API key,
  which a page can't send unless `CORS_ORIGINS` allows its origin, and
  behind a proxy the check would refuse the public host name.
- **No OAuth.** MCP's authorization flow isn't implemented; a key is set up
  by hand, as for the API.
- **No MCP client** (decision D-12): the analysis never calls other MCP
  servers, so no remote tool description reaches the planner.
