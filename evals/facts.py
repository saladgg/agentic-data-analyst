"""
Reference answers for the agent's analyses (agent backlog BASE-3).

``facts.toml`` holds named reference queries over the seeded shop. Their
results are the known answers that agent evaluations (EVAL-2) score
against, so a change to the data changes the answers with it.
"""

import tomllib
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

FACTS = Path(__file__).resolve().parent / "facts.toml"


@dataclass(frozen=True)
class Fact:
    id: str
    description: str
    sql: str


def load_facts(path: Path = FACTS) -> dict[str, Fact]:
    facts: dict[str, Fact] = {}
    for entry in tomllib.loads(path.read_text())["facts"]:
        fact = Fact(entry["id"], entry["description"], entry["sql"])
        if fact.id in facts:
            raise ValueError(f"Duplicate fact id {fact.id!r}")
        facts[fact.id] = fact
    return facts


def compute(session: Session, fact: Fact) -> list[tuple]:
    """The fact's rows on the seeded shop that ``session`` reads."""
    try:
        return [tuple(row) for row in session.execute(text(fact.sql))]
    finally:
        session.rollback()
