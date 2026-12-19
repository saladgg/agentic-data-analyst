"""
The example dashboard and alerts (agent backlog RELY-3, RELY-5) ask for
metrics the service has, under the names Prometheus gives them.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MONITORING = ROOT / "example" / "monitoring"
DECLARED = re.compile(
    r'create_(counter|histogram|observable_gauge)\(\s*"([\w.]+)"(?:,\s*unit="([^"]+)")?'
)
UNITS = {"s": "_seconds", "USD": "_USD"}


def exported_names() -> set[str]:
    """OpenTelemetry names as Prometheus' OTLP receiver writes them."""
    source = (ROOT / "agentic_data_analyst" / "core" / "metrics.py").read_text()
    names = set()
    for kind, name, unit in DECLARED.findall(source):
        base = name.replace(".", "_") + UNITS.get(unit, "")
        suffixes = {
            "counter": ["_total"],
            "histogram": ["_bucket", "_sum", "_count"],
            "observable_gauge": [""],
        }[kind]
        names |= {base + suffix for suffix in suffixes}
    return names


@pytest.mark.parametrize("name", ["agent_dashboard.json", "agent_alerts.yaml"])
def test_every_metric_asked_for_exists(name):
    used = set(re.findall(r"\baibi_\w+", (MONITORING / name).read_text()))

    assert used and used <= exported_names()


def test_dashboard_panels_do_not_overlap_and_have_a_source():
    dashboard = json.loads((MONITORING / "agent_dashboard.json").read_text())
    taken = set()
    for panel in dashboard["panels"]:
        box = panel["gridPos"]
        cells = {
            (x, y)
            for x in range(box["x"], box["x"] + box["w"])
            for y in range(box["y"], box["y"] + box["h"])
        }
        assert not cells & taken and box["x"] + box["w"] <= 24
        taken |= cells
        if panel["type"] != "row":
            assert panel["datasource"]["uid"] == "${datasource}"
    assert len({p["id"] for p in dashboard["panels"]}) == len(dashboard["panels"])
