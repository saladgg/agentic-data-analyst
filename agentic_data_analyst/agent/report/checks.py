"""
Checks on the narrator's prose (agent backlog RPT-4; invariants I-6, I-9).

The narrator may only write numbers as placeholders for metrics, so any
number it spells out itself, in digits or in words, is an error. What is
allowed through: years and dates the run is about, quarters, ordinals,
and numbers that are part of a name in the data or of the user's own
wording ("the six months to December").

What this can't catch is a sentence that is wrong without a number
("Kenya did best"). That is what the human rubric in evals/README.md is
for.
"""

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from agentic_data_analyst.agent.report.models import (
    PROFILES,
    Report,
    Span,
)

PLACEHOLDER = re.compile(r"\{\{\s*(m|e):\s*([A-Za-z0-9_-]+)\s*\}\}")
_BRACES = re.compile(r"\{\{|\}\}")
_SENTENCE = re.compile(r"(?<=[.!?;])\s+")

_MONTH = (
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|"
    r"march|april|june|july|august|september|october|november|december)"
)
_YEAR = re.compile(r"(?<![\w.,$€£])(\d{4})(?![\w%]|[.,]\d)")
_DATE = re.compile(r"(?<![\w.,$€£])(\d{4})-\d{2}(?:-\d{2})?(?![\w%]|[.,]\d)")
_DAY_BEFORE = re.compile(rf"\b\d{{1,2}}\s+(?={_MONTH}\b)", re.IGNORECASE)
_DAY_AFTER = re.compile(rf"\b({_MONTH})\.?\s+\d{{1,2}}\b(?![%.,]?\d|%)", re.IGNORECASE)
_QUARTER = re.compile(r"\bQ[1-4]\b")
_ORDINAL = re.compile(r"\b(?:1st|2nd|3rd|[4-9]th|10th)\b", re.IGNORECASE)
_WORDS = (
    "zero two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty "
    "sixty seventy eighty ninety hundred hundreds thousand thousands million "
    "millions billion billions trillion dozen dozens percent percentage-points half "
    "halved halving twice thrice double doubled doubling triple tripled tripling "
    "quadruple quadrupled twofold threefold fourfold fivefold tenfold"
).split()
_NUMBER = re.compile(
    rf"\w*\d[\w.,]*%?|%|\b(?:{'|'.join(sorted(_WORDS, key=len, reverse=True))})\b",
    re.IGNORECASE,
)
_PHRASE = re.compile(rf"(?:\b\d[\d.,]*|\b(?:{'|'.join(_WORDS)}))\s+[a-z]+", re.I)

_CAUSAL = re.compile(
    r"\b(?:caus(?:e|es|ed|ing)|because|due to|driven by|drives?|drove|led to|"
    r"leads to|result(?:s|ed|ing)? (?:in|from)|as a result|thanks to|owing to|"
    r"attribut(?:ed|able) to|responsible for|explained by)\b",
    re.IGNORECASE,
)

CAUSAL_WARNING = "causal_language"


@dataclass(frozen=True)
class Problem:
    """Why a narrative was rejected; ``code`` is stable."""

    code: str
    message: str


@dataclass(frozen=True)
class Vocabulary:
    """What the prose of one run may contain."""

    # Every placeholder id the narrator was given, and each metric's segment.
    segments_by_metric: Mapping[str, str | None] = field(default_factory=dict)
    # Every segment the run has a metric for, cited or not. Longest first,
    # so "Home & Garden" isn't read as "Home".
    segments: tuple[str, ...] = ()
    evidence: frozenset[str] = frozenset()
    years: frozenset[str] = frozenset()
    # Names from the data that contain digits ("Product 500").
    names: tuple[str, ...] = ()
    objective: str = ""


def _blank(name: str, text: str) -> str:
    return re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text)


def numbers_in(text: str, vocabulary: Vocabulary) -> list[str]:
    """The numbers ``text`` spells out itself."""
    text = PLACEHOLDER.sub(" ", text)
    for name in sorted(vocabulary.names, key=len, reverse=True):
        if any(c.isnumeric() for c in name) and any(c.isalpha() for c in name):
            text = _blank(name, text)
    for phrase in _PHRASE.findall(vocabulary.objective):
        text = re.sub(rf"\b{re.escape(phrase)}\b", " ", text, flags=re.IGNORECASE)

    def known_year(match: re.Match[str]) -> str:
        return " " if match[1] in vocabulary.years else match[0]

    text = _DATE.sub(known_year, text)
    text = _DAY_BEFORE.sub(" ", text)
    text = _DAY_AFTER.sub(r"\1", text)
    text = _YEAR.sub(known_year, text)
    text = _ORDINAL.sub(" ", _QUARTER.sub(" ", text))
    found = _NUMBER.findall(text)
    # Fractions, superscripts and other numerals \d doesn't match.
    return found + [c for c in _NUMBER.sub(" ", text) if c.isnumeric()]


def text_problems(where: str, text: str, vocabulary: Vocabulary) -> Iterator[Problem]:
    """Everything wrong with one paragraph."""
    for kind, ref in PLACEHOLDER.findall(text):
        known = vocabulary.evidence if kind == "e" else vocabulary.segments_by_metric
        if ref not in known:
            yield Problem(
                "unknown_reference", f"{where}: {{{{{kind}:{ref}}}}} doesn't exist"
            )
    if _BRACES.search(PLACEHOLDER.sub(" ", text)):
        yield Problem("bad_placeholder", f"{where}: a placeholder is malformed")
    if found := numbers_in(text, vocabulary):
        shown = ", ".join(found[:5])
        yield Problem(
            "number", f"{where}: numbers not written as placeholders: {shown}"
        )
    yield from _misattributed(where, text, vocabulary)


def _misattributed(where: str, text: str, vocabulary: Vocabulary) -> Iterator[Problem]:
    """One segment's number in a sentence that only names others."""
    for sentence in _SENTENCE.split(text):
        rest = PLACEHOLDER.sub(" ", sentence)
        named = set()
        for segment in vocabulary.segments:
            without = _blank(segment, rest)
            if without != rest:
                named.add(segment)
                rest = without
        for metric_id in metrics_in(sentence):
            about = vocabulary.segments_by_metric.get(metric_id)
            if about and named and about not in named:
                yield Problem(
                    "wrong_segment",
                    f"{where}: {{{{m:{metric_id}}}}} is about {about}, but the "
                    f"sentence names {', '.join(sorted(named))}",
                )


def metrics_in(text: str) -> list[str]:
    return [ref for kind, ref in PLACEHOLDER.findall(text) if kind == "m"]


def warnings_in(texts: Iterable[str]) -> list[str]:
    """Wording a reader should be wary of. Doesn't reject the narrative."""
    found = any(_CAUSAL.search(PLACEHOLDER.sub(" ", t)) for t in texts)
    return [CAUSAL_WARNING] if found else []


def check_complete(report: Report) -> None:
    """
    Every section of the profile is there, in order, and says something.

    Raises:
        ValueError: it isn't (a bug in the builder).
    """
    expected = PROFILES[report.metadata.profile]
    if tuple(s.key for s in report.sections) != expected:
        raise ValueError(f"a report needs the sections {', '.join(expected)}")
    empty = [s.key for s in report.sections if not s.blocks]
    if empty:
        raise ValueError(f"empty report sections: {', '.join(empty)}")


def coverage(report: Report, vocabulary: Vocabulary) -> tuple[int, int]:
    """
    (resolved, all) quantitative tokens in the report's prose: numbers that
    are a metric's, and those plus any spelled out in text. Equal unless
    something is wrong.
    """

    def count(span: Span) -> tuple[int, int]:
        if span.kind == "metric":
            return 1, 1
        if span.kind == "text":
            return 0, len(numbers_in(span.text, vocabulary))
        return 0, 0

    counts = [count(span) for span in report.spans()]
    return sum(c[0] for c in counts), sum(c[1] for c in counts)
