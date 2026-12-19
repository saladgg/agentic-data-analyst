"""
Report renderers (agent backlog RPT-5; decision D-6). Both are pure
functions of a stored ``Report``: the same report always renders to the
same text.
"""

from agentic_data_analyst.agent.report.render.html import render_html
from agentic_data_analyst.agent.report.render.markdown import render_markdown
from agentic_data_analyst.agent.report.render.version import RENDERER_VERSION

__all__ = ["RENDERER_VERSION", "render_html", "render_markdown"]
