"""
Operator-supplied context for SQL generation (audit FEAT-3): a glossary
of business terms and example question/SQL pairs, from the TOML file named
by ``SEMANTIC_CONTEXT_FILE``::

    [glossary]
    revenue = "Sum of quantity * unit_price over completed orders."

    [[examples]]
    question = "How many orders were completed?"
    sql = "SELECT COUNT(*) FROM orders WHERE status = 'completed'"

Loaded once at startup. Each example's SQL must pass the SQL guard (one
safe read query), so a bad file fails the boot rather than teaching the
model something the guard would reject.
"""

import hashlib
import json
import tomllib
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from agentic_data_analyst.services.sql_validator import validate_sql

MAX_GLOSSARY_TERMS = 100
MAX_EXAMPLES = 20


class SemanticContextError(ValueError):
    """The semantic context file is malformed."""


@dataclass(frozen=True)
class Example:
    question: str
    sql: str


@dataclass(frozen=True)
class SemanticContext:
    glossary: tuple[tuple[str, str], ...] = ()
    examples: tuple[Example, ...] = field(default=())

    @cached_property
    def fingerprint(self) -> str:
        """Part of the response cache key: new context, new answers."""
        material = json.dumps(
            {
                "glossary": self.glossary,
                "examples": [(e.question, e.sql) for e in self.examples],
            }
        )
        return hashlib.sha256(material.encode()).hexdigest()[:32]

    @property
    def glossary_text(self) -> str:
        return "\n".join(f"- {term}: {meaning}" for term, meaning in self.glossary)

    @property
    def examples_text(self) -> str:
        return "\n\n".join(
            f"Question: {e.question}\nSQL: {e.sql}" for e in self.examples
        )

    @classmethod
    def load(cls, path: Path | None) -> "SemanticContext":
        if path is None:
            return cls()
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise SemanticContextError(
                f"Can't read SEMANTIC_CONTEXT_FILE {path}: {exc}"
            ) from exc
        return cls.from_mapping(data)

    @classmethod
    def from_mapping(cls, data: dict[str, object]) -> "SemanticContext":
        unknown = set(data) - {"glossary", "examples"}
        if unknown:
            raise SemanticContextError(f"Unknown sections: {sorted(unknown)}")

        glossary_data = data.get("glossary", {})
        if not isinstance(glossary_data, dict) or not all(
            isinstance(v, str) for v in glossary_data.values()
        ):
            raise SemanticContextError("[glossary] must map terms to strings")
        if len(glossary_data) > MAX_GLOSSARY_TERMS:
            raise SemanticContextError(
                f"[glossary] has more than {MAX_GLOSSARY_TERMS} terms"
            )

        examples_data = data.get("examples", [])
        if not isinstance(examples_data, list) or len(examples_data) > MAX_EXAMPLES:
            raise SemanticContextError(
                f"[[examples]] must be a list of at most {MAX_EXAMPLES} entries"
            )
        examples = []
        for index, item in enumerate(examples_data, start=1):
            if (
                not isinstance(item, dict)
                or set(item) != {"question", "sql"}
                or not all(isinstance(v, str) and v.strip() for v in item.values())
            ):
                raise SemanticContextError(
                    f"Example {index} needs exactly a question and an sql string"
                )
            try:
                validate_sql(item["sql"])
            except ValueError as exc:
                raise SemanticContextError(
                    f"Example {index}'s SQL is rejected by the guard: {exc}"
                ) from exc
            examples.append(Example(item["question"].strip(), item["sql"].strip()))

        return cls(
            glossary=tuple((k.strip(), v.strip()) for k, v in glossary_data.items()),
            examples=tuple(examples),
        )
