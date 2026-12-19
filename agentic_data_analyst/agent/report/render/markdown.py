"""
The canonical rendering. Every piece of text is escaped, so a segment
named ``[click](http://evil)`` or ``# Title`` stays text in any Markdown
viewer, including ones that allow raw HTML or turn bare URLs into links.
"""

import re

from agentic_data_analyst.agent.report.models import (
    BulletList,
    ChartBlock,
    CodeBlock,
    FindingBlock,
    Paragraph,
    Report,
    Section,
    Span,
    Spans,
    TableBlock,
)
from agentic_data_analyst.agent.report.render.footer import footer_lines

_SPECIAL = re.compile(r"([\\`*_{}\[\]<>|#~$&])")
# What would start a list, a heading or a rule at the start of a line.
_LINE_START = re.compile(r"^(\s*)([-+=]|\d+(?=[.)]))")
_AUTOLINK = re.compile(r"(?<=[A-Za-z])(?=://)|(?<=www)(?=\.)|(?=@)", re.IGNORECASE)


def escape(text: str) -> str:
    flat = " ".join(text.split()) if text.strip() else text
    lead = " " if text[:1].isspace() and text.strip() else ""
    tail = " " if text[-1:].isspace() and text.strip() else ""
    return lead + _AUTOLINK.sub(r"\\", _SPECIAL.sub(r"\\\1", flat)) + tail


def _span(span: Span) -> str:
    shown = escape(span.text)
    return f"**{shown}**" if span.kind == "metric" and shown.strip() else shown


def line(spans: Spans) -> str:
    """Spans as one line that can't start a block of its own."""
    text = "".join(_span(s) for s in spans).strip()
    return _LINE_START.sub(
        lambda m: m[1] + (f"\\{m[2]}" if not m[2].isdigit() else f"{m[2]}\\"), text
    )


def _finding(block: FindingBlock) -> list[str]:
    title = "".join(escape(s.text) for s in block.title)
    lines = [f"- **{title}** ({escape(block.id)}): {line(block.statement)}"]
    lines += [f"  - Caveat: {escape(c)}" for c in block.caveats]
    return lines


def _table(block: TableBlock) -> list[str]:
    source = ", ".join(escape(s.text) for s in block.evidence)
    lines = [
        f"**{escape(block.title)}**" + (f" ({source})" if source else ""),
        "",
        "| " + " | ".join(escape(c.name) or " " for c in block.columns) + " |",
        "|" + "|".join(" ---: " if c.numeric else " --- " for c in block.columns) + "|",
    ]
    lines += [
        "| " + " | ".join(escape(c.text) or " " for c in row) + " |"
        for row in block.rows
    ]
    if not block.rows:
        lines += ["", "No rows."]
    if block.note:
        lines += ["", f"*{escape(block.note)}*"]
    return lines


def _code(block: CodeBlock) -> list[str]:
    runs = re.findall(r"`+", block.code)
    fence = "`" * max(3, 1 + max(map(len, runs), default=0))
    return [f"**{line(block.title)}**", "", fence + block.language, block.code, fence]


def _section(section: Section) -> list[str]:
    lines = [f"## {escape(section.title)}"]
    in_findings = False
    for block in section.blocks:
        if not (in_findings and isinstance(block, FindingBlock)):
            lines.append("")
        in_findings = isinstance(block, FindingBlock)
        match block:
            case Paragraph():
                lines.append(line(block.spans))
            case BulletList():
                lines += [f"**{escape(block.title)}**", ""]
                lines += [f"- {line(item)}" for item in block.items]
            case FindingBlock():
                lines += _finding(block)
            case TableBlock():
                lines += _table(block)
            case ChartBlock():
                lines.append(f"*Chart: {escape(block.description)}*")
            case _:
                lines += _code(block)
    return lines


def render_markdown(report: Report) -> str:
    meta = report.metadata
    parts = [
        "# Analysis report",
        "",
        f"**Objective:** {escape(meta.objective)}",
    ]
    for section in report.sections:
        parts += ["", *_section(section)]
    parts += ["", "---", ""]
    parts += [f"- {escape(text)}" for text in footer_lines(report)]
    return "\n".join(parts) + "\n"
