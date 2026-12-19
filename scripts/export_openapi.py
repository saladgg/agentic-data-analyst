"""
Writes the API's OpenAPI schema to web/openapi.json, which the web app's
types are generated from (agent backlog WEB-2):

    make web-types

tests/test_openapi_schema.py fails when the committed file is out of date.
"""

import json
from pathlib import Path

from agentic_data_analyst.core.config import Settings
from agentic_data_analyst.main import create_app

TARGET = Path(__file__).resolve().parents[1] / "web" / "openapi.json"


def render() -> str:
    """The schema with every optional route mounted; no server, no database."""
    cfg = Settings(
        _env_file=None,
        env="development",
        api_key="export-only",
        database_url="sqlite://",
        agent_enabled=True,
        agent_database_url="sqlite://",
    )
    schema = create_app(cfg).openapi()
    # Changes with every release, and says nothing about the contract.
    schema["info"]["version"] = "0"
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    TARGET.write_text(render())
    print(f"wrote {TARGET}")
