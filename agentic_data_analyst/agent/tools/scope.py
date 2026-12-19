"""
``describe_scope``: what this client may query (agent backlog TOOL-2).

The client's narrowed scope (tables, visible columns, notes, sample
values) and the glossary: exactly what SQL generation sees for this
client, so a plan never relies on a table or column the client can't
read.
"""

from pydantic import BaseModel, ConfigDict

from agentic_data_analyst.agent.tools.base import ToolContext


class DescribeScopeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DescribeScopeOutput(BaseModel):
    description: str
    glossary: str


class DescribeScope:
    name = "describe_scope"
    description = (
        "The tables and columns this client may query, with their notes, "
        "and the business glossary. Takes no input."
    )
    input_model = DescribeScopeInput
    output_model = DescribeScopeOutput
    side_effects = "none"
    timeout_seconds = 30.0

    def run(self, args: BaseModel, ctx: ToolContext) -> DescribeScopeOutput:
        ctx.checkpoint()
        ctx.check_time()
        with ctx.sessions() as db:
            scope = ctx.pipeline.scope(db, ctx.client_id)
        return DescribeScopeOutput(
            description=scope.description,
            glossary=ctx.pipeline.context.glossary_text,
        )
