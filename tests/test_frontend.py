"""
Streamlit demo helpers (audit CQ-3). Skipped without the `frontend`
dependency group.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("plotly")
requests = pytest.importorskip("requests")

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


def load(name):
    # By path: the demo's modules are top-level `api` and `utils`.
    spec = importlib.util.spec_from_file_location(
        f"frontend_{name}", FRONTEND / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


utils = load("utils")
api = load("api")


@pytest.fixture(scope="module")
def investigate():
    """The tab imports its siblings by name, as `streamlit run` provides them."""
    pytest.importorskip("streamlit")
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "api", api)
        yield load("investigate")


# ---------------------------------------------------------------------------
# auto_chart
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "frame, expected",
    [
        # The old code read columns 2 and 3 and crashed on these.
        ({"name": ["a", "b"], "revenue": [1, 2]}, ("name", "revenue")),
        (
            {"id": [1, 2], "name": ["a", "b"], "revenue": [1.0, 2.0]},
            ("name", "revenue"),
        ),
        ({"customer_id": [7, 8], "total": [1, 2]}, None),
        ({"year": [2024, 2025], "revenue": [1, 2]}, ("year", "revenue")),
        ({"name": ["a"], "active": [True]}, None),
        ({"name": ["a"], "city": ["x"]}, None),
        ({"revenue": [1, 2]}, None),
    ],
)
def test_chart_columns(frame, expected):
    assert utils.pick_chart_columns(pd.DataFrame(frame)) == expected


def test_auto_chart_draws_label_against_measure():
    fig = utils.auto_chart(pd.DataFrame({"name": ["a", "b"], "revenue": [1, 2]}))

    assert fig is not None
    assert fig.layout.title.text == "revenue by name"


@pytest.mark.parametrize(
    "frame", [pd.DataFrame(), pd.DataFrame({"name": ["a"], "city": ["x"]})]
)
def test_auto_chart_skips_unchartable_results(frame):
    assert utils.auto_chart(frame) is None


# ---------------------------------------------------------------------------
# call_backend
# ---------------------------------------------------------------------------


class Response:
    def __init__(self, status_code, body=None, headers=None):
        self.status_code = status_code
        self.ok = status_code < 400
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


@pytest.fixture()
def post(monkeypatch):
    calls = []
    monkeypatch.setattr(api, "API_KEY", "k")
    monkeypatch.setattr(api, "API_BASE_URL", "http://api")

    def respond_with(response):
        def fake_request(method, url, **kwargs):
            calls.append((url, {"method": method, **kwargs}))
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(api.requests, "request", fake_request)
        return calls

    return respond_with


def test_posts_to_the_route_without_a_trailing_slash(post):
    calls = post(Response(200, {"sql": "SELECT 1"}))

    assert api.call_backend("q", explain=False) == {"sql": "SELECT 1"}
    url, kwargs = calls[0]
    assert url == "http://api/api/v1/query" and kwargs["method"] == "POST"
    assert kwargs["json"] == {"question": "q", "explain": False}
    assert kwargs["headers"] == {"x-api-key": "k"}


def test_api_error_body_becomes_a_friendly_error(post):
    post(
        Response(
            422,
            {"detail": "The generated query was rejected.", "code": "unsafe_sql"},
            {"x-request-id": "abc"},
        )
    )

    with pytest.raises(api.ApiError) as exc:
        api.call_backend("q")

    assert (exc.value.message, exc.value.code, exc.value.request_id) == (
        "The generated query was rejected.",
        "unsafe_sql",
        "abc",
    )


def test_validation_errors_are_joined(post):
    post(Response(422, {"detail": [{"msg": "too short"}, {"msg": "bad"}]}))

    with pytest.raises(api.ApiError, match="too short; bad"):
        api.call_backend("q")


def test_rate_limit_mentions_retry_after(post):
    post(Response(429, {"detail": "Rate limit exceeded"}, {"Retry-After": "12"}))

    with pytest.raises(api.ApiError, match="Try again in 12s"):
        api.call_backend("q")


def test_non_json_error(post):
    post(Response(502))

    with pytest.raises(api.ApiError, match="HTTP 502"):
        api.call_backend("q")


def test_unreachable_api(post):
    post(requests.ConnectionError("refused"))

    with pytest.raises(api.ApiError, match="Can't reach the API at http://api"):
        api.call_backend("q")


def test_missing_key(monkeypatch):
    monkeypatch.setattr(api, "API_KEY", None)

    with pytest.raises(api.ApiError, match="Set API_KEY"):
        api.call_backend("q")


# ---------------------------------------------------------------------------
# Investigate (UX-1)
# ---------------------------------------------------------------------------


def test_a_missing_profile_is_made_on_demand(post, monkeypatch):
    answers = [
        Response(404, {"detail": "No such report.", "code": "report_not_found"}),
        Response(201, {"sections": []}),
    ]
    calls = post(None)
    monkeypatch.setattr(
        api.requests,
        "request",
        lambda method, url, **kw: (calls.append(method), answers.pop(0))[1],
    )

    assert api.get_report("r1", "executive") == {"sections": []}
    assert calls == ["GET", "POST"]


def test_other_report_errors_are_not_retried(post):
    calls = post(Response(404, {"detail": "No run.", "code": "run_not_found"}))

    with pytest.raises(api.ApiError, match="No run"):
        api.get_report("r1", "executive")
    assert len(calls) == 1


@pytest.mark.parametrize(
    "text, shown",
    [
        ("plain", "plain"),
        ("[x](http://e)", r"\[x\](http\://e)"),
        ("<b> $x$ :red[a]", r"\<b\> \$x\$ \:red\[a\]"),
        ("a\n# b", r"a \# b"),
        (5, "5"),
    ],
)
def test_run_text_is_escaped(investigate, text, shown):
    assert investigate.escape(text) == shown


def test_prose_keeps_spaces_and_marks_numbers(investigate):
    spans = [
        {"kind": "text", "text": "It fell by "},
        {"kind": "metric", "text": "83.3%"},
        {"kind": "data", "text": " in *Uganda*."},
    ]

    assert investigate.prose(spans) == r"It fell by **83.3%** in \*Uganda\*."


def test_step_lines_show_the_current_plans_progress(investigate):
    change = {"op": "period_change", "input": "s1", "from_period": "2025-07"}
    plan = {
        "steps": [
            {"id": "s1", "tool": "ask_data", "input": {"question": "Revenue?"}},
            {"id": "s2", "tool": "compute", "input": change},
            {
                "id": "s3",
                "tool": "compute",
                "input": {"op": "rank", "input": "s2", "by": "pct_change"},
            },
            {"id": "s4", "tool": "describe_scope", "input": {}},
        ]
    }
    steps = [
        {"step_id": "s0", "status": "completed", "error": None},  # an older plan's
        {"step_id": "s1", "status": "completed", "error": None},
        {"step_id": "s2", "status": "failed", "error": {"message": "No data."}},
        {"step_id": "s3", "status": "running", "error": None},
    ]

    assert investigate.step_lines(None, steps) == []
    assert investigate.step_lines(plan, steps) == [
        "✅ **s1** Revenue?",
        "❌ **s2** period change of s1 2025-07 to the end (No data.)",
        "⏳ **s3** rank of s2 by pct change",
        "▫️ **s4** read what this client may query",
    ]


def test_tables_keep_repeated_columns(investigate):
    frame = investigate.table_frame(
        {
            "columns": [{"name": "a"}, {"name": "a"}, {"name": ""}],
            "rows": [[{"text": "1"}, {"text": "2"}, {"text": "3"}]],
        }
    )

    assert list(frame.columns) == ["a", "a ", " "]
    assert frame.iloc[0].tolist() == ["1", "2", "3"]


def test_polling_reads_the_run_only_when_something_happened(investigate, monkeypatch):
    reads = []
    batches = [([{"id": 4}], 4), ([], 4), ([{"id": 5}], 5)]
    parts = {"": {"status": "executing"}, "plan": {"current": None}}

    def get_run(run_id, part=""):
        reads.append(part)
        return parts.get(part, {"steps": []})

    def get_events(run_id, after):
        events, next_after = batches.pop(0)
        return {"events": events, "next_after": next_after}

    monkeypatch.setattr(api, "get_run", get_run)
    monkeypatch.setattr(api, "get_events", get_events)
    seen = {}

    investigate.follow("r1", seen)
    assert reads == ["", "plan", "steps"] and seen["after"] == 4
    investigate.follow("r1", seen)
    assert len(reads) == 3
    investigate.follow("r1", seen)
    assert len(reads) == 6 and seen["run"]["status"] == "executing"
