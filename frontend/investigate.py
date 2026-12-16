"""
The Investigate tab (agent backlog UX-1): submit an objective, follow the
run's plan step by step, then read its findings, the evidence behind each
one, and the report.

Everything shown comes from the API; the tab computes nothing. Text from
runs is escaped before Markdown sees it: it can hold anything the
database does.
"""

import re
from datetime import UTC, datetime
from typing import Any

import pandas as pd
import streamlit as st

import api
from api import ApiError

POLL_SECONDS = 2.0
FINISHED = {"completed", "failed", "cancelled"}
STATUS = {
    "queued": "Waiting for a worker",
    "planning": "Planning the analysis",
    "executing": "Running the steps",
    "replanning": "A step failed; planning another way",
    "analysing": "Checking the numbers",
    "reporting": "Writing the report",
    "completed": "Completed",
    "failed": "Failed",
    "cancelled": "Cancelled",
}
ICONS = {"completed": "✅", "failed": "❌", "running": "⏳", "waiting": "▫️"}
PROFILES = {"Analyst (everything)": "analyst", "Executive": "executive"}
_SPECIAL = re.compile(r"([\\`*_{}\[\]<>|#~$&:@])")


def escape(text: object) -> str:
    """One line of plain text for st.markdown, whatever it contains."""
    return _SPECIAL.sub(r"\\\1", " ".join(str(text).split()))


def prose(spans: list[dict]) -> str:
    """Report text as Markdown, with the metrics' values in bold."""
    return "".join(
        f"**{escape(s['text'])}**"
        if s["kind"] == "metric"
        # Keep the spaces around the numbers.
        else re.sub(r"\S+", lambda m: escape(m[0]), s["text"])
        for s in spans
    )


def describe_step(step: dict) -> str:
    """What a plan step does, in a few words."""
    given = step["input"]
    if step["tool"] == "ask_data":
        return given["question"]
    if step["tool"] == "compute":
        words = [given["op"].replace("_", " "), "of", given["input"]]
        if given.get("from_period"):
            words += [given["from_period"], "to", given.get("to_period") or "the end"]
        if given.get("by"):
            words += ["by", given["by"].replace("_", " ")]
        return " ".join(words)
    return "read what this client may query"


def step_lines(plan: dict | None, steps: list[dict]) -> list[str]:
    """The current plan with each step's live status."""
    if plan is None:
        return []
    ran = {s["step_id"]: s for s in steps}
    lines = []
    for step in plan["steps"]:
        done = ran.get(step["id"], {})
        icon = ICONS[done.get("status", "waiting")]
        line = f"{icon} **{escape(step['id'])}** {escape(describe_step(step))}"
        if done.get("error"):
            line += f" ({escape(done['error']['message'])})"
        lines.append(line)
    return lines


def table_frame(block: dict) -> pd.DataFrame:
    """A report table; repeated column names stay apart."""
    names: list[str] = []
    for column in block["columns"]:
        name = column["name"] or " "
        while name in names:
            name += " "
        names.append(name)
    rows = [[cell["text"] for cell in row] for row in block["rows"]]
    return pd.DataFrame(rows, columns=names)


def show_error(error: ApiError) -> None:
    st.error(error.message)
    details = [
        f"code: {error.code}" if error.code else None,
        f"request id: {error.request_id}" if error.request_id else None,
    ]
    if any(details):
        st.caption(" · ".join(d for d in details if d))


def show_block(block: dict) -> None:
    match block["type"]:
        case "paragraph":
            st.markdown(prose(block["spans"]))
        case "list":
            st.markdown(f"**{escape(block['title'])}**")
            st.markdown("\n".join(f"- {prose(item)}" for item in block["items"]))
        case "finding":
            st.markdown(f"**{prose(block['title']).replace('**', '')}**")
            st.markdown(prose(block["statement"]))
            for caveat in block["caveats"]:
                st.caption(f"Caveat: {escape(caveat)}")
        case "chart":
            # theme=None: the colours are part of the spec.
            st.vega_lite_chart(block["spec"], use_container_width=True, theme=None)
        case "table":
            st.markdown(f"**{escape(block['title'])}**")
            st.dataframe(table_frame(block), hide_index=True)
            if block["note"]:
                st.caption(escape(block["note"]))
        case "code":
            st.markdown(f"**{prose(block['title'])}**")
            st.code(block["code"], language=block["language"])


def show_evidence(run_id: str, evidence_id: str) -> None:
    evidence = api.get_run(run_id, f"evidence/{evidence_id}")
    st.markdown(escape(evidence["question"]))
    st.code(evidence["sql"], language="sql")
    for assumption in evidence["assumptions"]:
        st.caption(f"Assumption: {escape(assumption)}")
    if evidence["truncated"]:
        st.warning("The query matched more rows than it may return.")
    st.dataframe(pd.DataFrame(evidence["rows"]), hide_index=True)


def show_findings(run_id: str, report: dict) -> None:
    """Each finding with the query results it rests on."""
    cited = {
        f["id"]: f["evidence_ids"] for f in api.get_run(run_id, "findings")["findings"]
    }
    (section,) = (s for s in report["sections"] if s["key"] == "findings")
    st.subheader(section["title"])
    for block in section["blocks"]:
        show_block(block)
        for evidence_id in cited.get(block.get("id"), []):
            # Loaded only when asked for.
            key = f"evidence-{block['id']}-{evidence_id}"
            if st.toggle("Show evidence", key=key):
                show_evidence(run_id, evidence_id)


def show_report(run_id: str) -> None:
    choice = st.radio("Report", list(PROFILES), horizontal=True)
    profile = PROFILES[choice or "Analyst (everything)"]
    report = api.get_report(run_id, profile)
    for column, (name, format, mime) in zip(
        st.columns([1, 1, 3]),
        (
            ("Markdown", "markdown", "text/markdown"),
            ("HTML", "html", "text/html"),
        ),
        strict=False,
    ):
        extension = "md" if format == "markdown" else format
        column.download_button(
            f"Download {name}",
            api.download_report(run_id, profile, format),
            file_name=f"report-{run_id}-{profile}.{extension}",
            mime=mime,
        )
    for section in report["sections"]:
        if section["key"] == "findings":
            show_findings(run_id, report)
            continue
        st.subheader(section["title"])
        for block in section["blocks"]:
            show_block(block)


def follow(run_id: str, seen: dict[str, Any]) -> dict:
    """
    The run's state, refreshed only when it has new events: one small
    request per poll while nothing happens.
    """
    events = api.get_events(run_id, seen.get("after", 0))
    if events["events"] or "run" not in seen:
        seen.update(
            after=events["next_after"],
            run=api.get_run(run_id),
            plan=api.get_run(run_id, "plan")["current"],
            steps=api.get_run(run_id, "steps")["steps"],
        )
    return seen


@st.fragment(run_every=POLL_SECONDS)
def progress(run_id: str) -> None:
    seen = st.session_state.setdefault(f"seen-{run_id}", {})
    try:
        follow(run_id, seen)
    except ApiError as error:
        show_error(error)
        return
    status = seen["run"]["status"]
    st.info(STATUS.get(status, status))
    for line in step_lines(seen["plan"], seen["steps"]):
        st.markdown(line)
    if status in FINISHED:
        st.rerun()  # the whole page: stop polling, show the outcome
    if st.button("Cancel"):
        try:
            api.cancel_run(run_id)
        except ApiError as error:
            show_error(error)


def outcome(run_id: str, seen: dict[str, Any]) -> None:
    run = seen["run"]
    with st.expander(f"Plan and steps ({STATUS[run['status']].lower()})"):
        for line in step_lines(seen["plan"], seen["steps"]):
            st.markdown(line)
    if run["status"] == "completed":
        show_report(run_id)
    elif run["error"]:
        st.error(escape(run["error"]["message"]))
        st.caption(f"code: {escape(run['error']['code'])}")
    else:
        st.info("The run was cancelled.")


def investigate() -> None:
    with st.form("investigate"):
        objective = st.text_area(
            "What do you want to find out?",
            placeholder="e.g. Compare monthly revenue by country for the last six "
            "months and identify the largest decline.",
        )
        as_of = st.date_input("As of", value=datetime.now(UTC).date())
        submitted = st.form_submit_button("Investigate")
    if submitted and objective.strip():
        try:
            run = api.start_run(objective, str(as_of))
            st.session_state["run_id"] = run["id"]
        except ApiError as error:
            st.session_state.pop("run_id", None)
            if error.status == 404:
                st.error("This API doesn't run analyses. Set AGENT_ENABLED=true.")
            else:
                show_error(error)
    run_id = st.session_state.get("run_id")
    if run_id is None:
        return
    seen = st.session_state.get(f"seen-{run_id}", {})
    if seen.get("run", {}).get("status") not in FINISHED:
        progress(run_id)
        return
    try:
        outcome(run_id, seen)
    except ApiError as error:
        show_error(error)
