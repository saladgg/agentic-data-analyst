"""Response schema for what a client may ask about (agent backlog WEB-10)."""

from pydantic import BaseModel, Field


class CatalogueColumn(BaseModel):
    name: str
    description: str | None = Field(description="The column's COMMENT, if it has one.")


class CatalogueTable(BaseModel):
    name: str
    description: str | None = Field(description="The table's COMMENT, if it has one.")
    columns: list[CatalogueColumn]


class CatalogueResponse(BaseModel):
    tables: list[CatalogueTable] = Field(
        description="What the client may query, without redacted columns."
    )
    questions: list[str] = Field(
        description=(
            "The operator's example questions (SEMANTIC_CONTEXT_FILE) that this "
            "client's access covers."
        )
    )
