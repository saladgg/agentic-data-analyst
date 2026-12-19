"""The metadata every rendering ends with."""

from agentic_data_analyst.agent.report.models import Report, SectionKey


def footer_lines(report: Report) -> list[str]:
    meta = report.metadata
    info = meta.narrative
    lines = [
        f"Run {meta.run_id}, as of {meta.as_of}.",
        f"Generated {meta.generated_at:%Y-%m-%d %H:%M} UTC; profile {meta.profile}, "
        f"report version {meta.report_version}.",
    ]
    if meta.freshness is not None:
        oldest, newest = meta.freshness.oldest, meta.freshness.newest
        read = f"{oldest:%Y-%m-%d %H:%M}"
        if f"{newest:%Y-%m-%d %H:%M}" != read:
            read += f" to {newest:%Y-%m-%d %H:%M}"
        cached = meta.freshness.cached_results
        lines.append(
            f"Data read {read} UTC"
            + (f"; cached results: {cached}." if cached else ".")
        )
    if info.source == "model":
        text = f"Text written by {meta.models.narrate}; numbers inserted by code."
        if info.warnings:
            text += " Some wording suggests a cause; the data doesn't show one."
        lines.append(text)
    else:
        lines.append("Text from fixed phrases; no language model wrote any of it.")
    sql = ", ".join(meta.models.sql)
    lines.append(
        f"Planned by {meta.models.plan}" + (f"; SQL by {sql}." if sql else ".")
    )
    if meta.evidence and not report.has(SectionKey.EVIDENCE):
        listed = ", ".join(f"{e.label} = {e.id}" for e in meta.evidence)
        lines.append(f"Evidence: {listed}.")
    return lines
