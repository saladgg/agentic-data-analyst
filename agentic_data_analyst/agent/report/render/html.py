"""
HTML rendering (agent backlog RPT-5; invariant I-8): one self-contained
page from a fixed Jinja2 template with autoescape on. Nothing from the
report is marked safe; chart specs are embedded as JSON (``tojson``
escapes ``<``, ``>`` and ``&``) in a script element that isn't run.

Charts are drawn by Vega from a CDN, pinned by version and checked by
hash. The page carries its own Content-Security-Policy: only those files
and the one inline script here may run, with no eval (Vega's interpreter
is used instead) and no network access. Without JavaScript or the CDN,
the table next to each chart has the same numbers.
"""

import base64
import hashlib
from dataclasses import dataclass

from jinja2 import Environment, PackageLoader, StrictUndefined
from markupsafe import Markup

from agentic_data_analyst.agent.report.models import Report, SectionKey
from agentic_data_analyst.agent.report.render.footer import footer_lines


@dataclass(frozen=True)
class Script:
    url: str
    integrity: str


_CDN = "https://cdn.jsdelivr.net/npm"
SCRIPTS = (
    Script(
        f"{_CDN}/vega@6.4.2/build/vega.min.js",
        "sha384-0WD539jWvNZawBTWFMW3mp2MPRoW4WZaTU76MB80Q58cvQvBYLCe5Fe+qelH1jRD",
    ),
    Script(
        f"{_CDN}/vega-lite@6.5.0/build/vega-lite.min.js",
        "sha384-pV2l7nzmyxZh02knvUH7N8zvtyCYsYiGt+SsE/emG/dFiBI6G0YJZFZ2FzEX72P3",
    ),
    Script(
        f"{_CDN}/vega-embed@7.5.0/build/vega-embed.min.js",
        "sha384-knIuhlv6KXKTVw5eBsPAWjsdij+tLDTNHnXafdPuZwVJBUhXfdBcwGasaN2IwkF7",
    ),
)
DRAW = """
for (const figure of document.querySelectorAll("figure.chart")) {
  if (!window.vegaEmbed) break;
  const spec = JSON.parse(figure.querySelector("script").textContent);
  const target = figure.querySelector(".plot");
  vegaEmbed(target, spec, { actions: false, ast: true, renderer: "svg" })
    .then(() => figure.classList.add("drawn"))
    .catch((error) => console.error(error));
}
""".strip()


def _hash(script: str) -> str:
    digest = hashlib.sha256(script.encode()).digest()
    return f"'sha256-{base64.b64encode(digest).decode()}'"


CSP = "; ".join(
    (
        "default-src 'none'",
        f"script-src {_hash(DRAW)} {' '.join(s.url for s in SCRIPTS)}",
        # Vega sets styles on the elements it draws.
        "style-src 'unsafe-inline'",
        "img-src data:",
        "base-uri 'none'",
        "form-action 'none'",
    )
)

_ENVIRONMENT = Environment(
    loader=PackageLoader("agentic_data_analyst.agent.report.render", "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_html(report: Report) -> str:
    charts = any(b.type == "chart" for s in report.sections for b in s.blocks)
    return _ENVIRONMENT.get_template("report.html.j2").render(
        report=report,
        footer=footer_lines(report),
        anchors=report.has(SectionKey.EVIDENCE),
        csp=CSP,
        scripts=SCRIPTS if charts else (),
        # Our own constant, and the CSP allows exactly this text.
        draw_script=Markup(DRAW),  # noqa: S704
    )
