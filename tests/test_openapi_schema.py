"""web/openapi.json, which the web app's types come from, is up to date."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_web_apps_copy_of_the_schema_is_current():
    path = ROOT / "scripts" / "export_openapi.py"
    spec = importlib.util.spec_from_file_location("export_openapi", path)
    assert spec and spec.loader
    export = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(export)

    current = (ROOT / "web" / "openapi.json").read_text()

    assert current == export.render(), "The API changed: run `make web-types`."
