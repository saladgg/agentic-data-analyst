"""
Report renderers (agent backlog RPT-5; decision D-6). Both are pure
functions of a stored ``Report``: the same report always renders to the
same text.
"""

from ai_bi_analytics.agent.report.render.html import render_html
from ai_bi_analytics.agent.report.render.markdown import render_markdown
from ai_bi_analytics.agent.report.render.version import RENDERER_VERSION

__all__ = ["RENDERER_VERSION", "render_html", "render_markdown"]
