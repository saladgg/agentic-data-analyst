"""
The agent evaluation harness (agent backlog EVAL-1): case loading, the
task-aware replay provider, scoring, and full runs on SQLite. The real
cases (evals/agent_cases.toml) use Postgres date functions, so CI runs
them on Postgres (`make eval-agent-replay`); here a small cases file with
portable SQL exercises the same machinery.
"""

import json
import tomllib

import pytest
from agentic_data_analyst.services.llm_client import LLMUsage, ResponseFormat
from evals import agent_run

from tests.fakes import FakeProvider

PER_COUNTRY = "SELECT country, COUNT(id) AS customers FROM customers GROUP BY country"
PER_CATEGORY = (
    "SELECT category, SUM(unit_price) AS list_total FROM products GROUP BY category"
)

# The second case's plan is a JSON string, as a recording from a live run
# would be; the first's is a TOML table.
CATEGORY_PLAN = json.dumps(
    {
        "objective_restated": "List price total per category.",
        "assumptions": [],
        "limitation": None,
        "steps": [
            {
                "id": "s1",
                "tool": "ask_data",
                "question": "List total per category",
                "expects": {"segment": "category", "measure": "total", "period": None},
                "depends_on": [],
            }
        ],
    },
    indent=2,
)

CASES = f"""
[[cases]]
id = "customers_per_country"
objective = "How many customers does each country have?"
as_of = "2025-12-31"

[[cases.plans]]
objective_restated = "Customers per country."

[[cases.plans.steps]]
id = "s1"
tool = "ask_data"
question = "Customers per country"
expects = {{ segment = "country", measure = "customers" }}
depends_on = []

[cases.sql]
"Customers per country" = ["{PER_COUNTRY}"]

[[cases.evidence]]
roles = ["measure", "segment"]
sql = "{PER_COUNTRY}"

[[cases]]
id = "list_price_per_category"
objective = "What is the list price total per category?"
as_of = "2025-12-31"
plans = ['''
{CATEGORY_PLAN}
''']

[cases.sql]
"List total per category" = ["{PER_CATEGORY}"]

[[cases.evidence]]
roles = ["measure", "segment"]
sql = "{PER_CATEGORY}"

[[cases]]
id = "no_marketing_data"
objective = "What did our ads return?"
as_of = "2025-12-31"
limitation = true

[[cases.plans]]
objective_restated = "Return on ad spend."
limitation = "No marketing data."
steps = []
"""


@pytest.fixture()
def cases_file(tmp_path):
    path = tmp_path / "agent_cases.toml"
    path.write_text(CASES)
    return path


@pytest.fixture()
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'shop.db'}"


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


def test_the_real_cases_load_and_are_replayable():
    cases = agent_run.load_agent_cases()

    assert {c.id for c in cases} >= {
        "h2_decline_country_and_category",
        "contract_mismatch_then_rephrase",
        "replan_after_query_failed",
        "limitation_no_marketing_data",
    }
    for case in cases:
        assert case.plans, case.id
        questions = {
            agent_run.normalise_question(step["question"])
            for plan in case.plans
            for step in json.loads(plan)["steps"]
            if step.get("question")
        }
        # Every question a recorded plan asks has a recorded answer.
        assert questions == set(case.sql), case.id


def test_normalise_question():
    assert agent_run.normalise_question("  Revenue  PER\tMonth\n\nretry") == (
        "revenue per month"
    )


def test_case_file_errors(tmp_path):
    duplicate = tmp_path / "dup.toml"
    duplicate.write_text(
        '[[cases]]\nid = "a"\nobjective = "o"\nas_of = "2025-01-01"\n' * 2
    )
    both = tmp_path / "both.toml"
    both.write_text(
        '[[cases]]\nid = "a"\nobjective = "o"\nas_of = "2025-01-01"\n'
        '[[cases.evidence]]\nsql = "SELECT 1"\nfact = "x"\n'
    )

    with pytest.raises(ValueError, match="Duplicate"):
        agent_run.load_agent_cases(duplicate)
    with pytest.raises(ValueError, match="exactly one of"):
        agent_run.load_agent_cases(both)


def test_expected_evidence_can_name_a_fact():
    (case,) = [
        c
        for c in agent_run.load_agent_cases()
        if c.id == "scope_then_revenue_and_orders"
    ]

    assert "SUM" in case.evidence[0].sql.upper()
    assert case.evidence[0].roles == ("measure", "period", "segment")


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def test_replay_answers_by_task(cases_file):
    (case, *_) = agent_run.load_agent_cases(cases_file)
    provider = agent_run.AgentReplayProvider(case)
    plan_format = ResponseFormat("analysis_plan", {})
    sql_format = ResponseFormat("sql_query", {})

    def complete(prompt, response_format):
        return provider.complete(
            system="s",
            prompt=prompt,
            model="m",
            max_tokens=1,
            response_format=response_format,
        )

    assert json.loads(complete("", plan_format).text)["steps"][0]["id"] == "s1"
    assert complete("", plan_format).text == "no recorded plan"
    # A contract retry appends to the question: same key, next answer.
    retry = (
        "<question>\nCustomers per country\n\n"
        "The previous answer didn't fit\n</question>"
    )
    first = complete(retry, sql_format)
    assert json.loads(first.text)["sql"] == PER_COUNTRY
    assert first.usage == LLMUsage()
    assert json.loads(complete(retry, sql_format).text)["sql"] == (
        "SELECT 'no recorded answer'"
    )
    assert "no recorded answer" in complete("no tags", sql_format).text
    provider.close()


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def test_replay_run_scores_every_case(db_url, cases_file, tmp_path, capsys):
    report = tmp_path / "report.json"

    code = agent_run.main(
        [
            "--database-url",
            db_url,
            "--cases-file",
            str(cases_file),
            "--report",
            str(report),
        ]
    )

    assert code == 0, capsys.readouterr().out
    data = json.loads(report.read_text())
    assert data["summary"]["accuracy"] == 1.0
    by_id = {r["id"]: r for r in data["results"]}
    assert by_id["customers_per_country"]["llm_calls"] == 2  # plan + SQL
    assert by_id["customers_per_country"]["evidence"] == 1
    assert by_id["no_marketing_data"]["llm_calls"] == 1
    assert "agent accuracy 3/3" in capsys.readouterr().out


@pytest.mark.parametrize(
    "change, reason",
    [
        ('status = "failed"\n', "status completed, expected failed"),
        ("replans = 1\n", "0 re-plans, expected 1"),
        ("limitation = true\n", "limitation False, expected True"),
    ],
)
def test_mismatches_are_reported(db_url, tmp_path, change, reason):
    path = tmp_path / "cases.toml"
    first = CASES.split("[[cases]]")[1]
    head, rest = first.split("\n", 1)
    path.write_text("[[cases]]" + head + "\n" + change + rest)

    (result,) = agent_run.run(db_url, cases_path=path)

    assert not result.passed
    assert result.reason == reason


def test_evidence_mismatches_are_reported(db_url, tmp_path):
    first = "[[cases]]" + CASES.split("[[cases]]")[1]
    variants = {
        "count": first + '\n[[cases.evidence]]\nroles = []\nsql = "SELECT 1"\n',
        "roles": first.replace('roles = ["measure", "segment"]', 'roles = ["period"]'),
        "rows": first.replace(
            f'sql = "{PER_COUNTRY}"\n\n', "sql = \"SELECT 'x', 1\"\n\n"
        ),
    }
    reasons = {}
    for name, text in variants.items():
        path = tmp_path / f"{name}.toml"
        path.write_text(text)
        (result,) = agent_run.run(db_url, cases_path=path)
        reasons[name] = result.reason

    assert reasons["count"] == "1 evidence rows, expected 2"
    assert reasons["roles"].startswith("evidence 1 has roles ['measure', 'segment']")
    assert reasons["rows"].startswith("evidence 1 rows differ")


COMPUTED = f"""
[[cases]]
id = "top_country"
objective = "Which country has the most customers?"
as_of = "2025-12-31"

[[cases.plans]]
[[cases.plans.steps]]
id = "s1"
tool = "ask_data"
question = "Customers per country"
expects = {{ segment = "country", measure = "customers" }}
[[cases.plans.steps]]
id = "s2"
tool = "compute"
compute = {{ op = "rank", input = "s1", by = "value", order = "desc", top = 1 }}

[cases.sql]
"Customers per country" = ["{PER_COUNTRY}"]

[[cases.evidence]]
roles = ["measure", "segment"]
sql = "{PER_COUNTRY}"

[[cases.findings]]
topic = "highest"
metric = "value"
sql = "{PER_COUNTRY} ORDER BY customers DESC LIMIT 1"
segment = "country"
value = "customers"
"""


@pytest.mark.parametrize(
    "old, new, reason",
    [
        ("", "", "ok"),
        ('topic = "highest"', 'topic = "lowest"', "no finding: lowest value for Kenya"),
        (
            'value = "customers"',
            'value = "wrong"',
            "highest value for Kenya is 4, expected 5.0",
        ),
        (
            'value = "customers"',
            'value = "customers"\ncaveat = "tie"',
            "highest value for Kenya lacks the caveat tie",
        ),
    ],
)
def test_findings_are_scored_on_identity_and_value(db_url, tmp_path, old, new, reason):
    path = tmp_path / "cases.toml"
    text = COMPUTED.replace(old, new) if old else COMPUTED
    if "wrong" in new:
        text = text.replace(
            f"{PER_COUNTRY} ORDER BY",
            "SELECT country, COUNT(id) + 1 AS wrong, COUNT(id) AS customers "
            "FROM customers GROUP BY country ORDER BY",
        )
    path.write_text(text)

    (result,) = agent_run.run(db_url, cases_path=path)

    assert result.reason == reason
    assert result.passed is (reason == "ok") and result.findings == 1


def test_the_milestone_case_scores_the_planted_decline():
    cases = {c.id: c for c in agent_run.load_agent_cases()}

    (finding,) = cases["milestone_largest_decline"].findings

    assert (finding.topic, finding.metric) == ("largest_decrease", "pct_change")
    assert (finding.segment, finding.value) == ("country", "pct_change")
    assert {c.id for c in cases.values() if c.findings} == {
        "milestone_largest_decline",
        "fastest_growing_category",
        "revenue_share_by_segment",
        "total_with_a_missing_month",
        "follow_up_for_a_missing_period",
        # Runs that wait for a person first.
        "ambiguous_objective_asks",
        "approved_plan_runs",
        "costly_plan_waits_for_approval",
        # The same runs with a narrator that misbehaves.
        *(id_ for id_ in cases if id_.startswith("narrator_")),
    }


# ---------------------------------------------------------------------------
# Reports (EVAL-3)
# ---------------------------------------------------------------------------

NARRATIVE = """
[[cases.narratives]]
summary = ["The most customers: {{m:s2m1}} ({{e:E1}})."]
interpretation = ["It leads."]
recommendations = []
next_questions = []
caveats = []
"""


def reported(db_url, tmp_path, report, narratives=NARRATIVE, update=False):
    path = tmp_path / "cases.toml"
    path.write_text(COMPUTED + narratives + "\n[cases.report]\n" + report)
    (result,) = agent_run.run(db_url, cases_path=path, update_golden=update)
    return result


def test_reports_are_scored(db_url, tmp_path):
    good = reported(db_url, tmp_path, 'narrative = "model"\n')
    invented = reported(
        db_url,
        tmp_path,
        'narrative = "template"\nrejected = ["number"]\n',
        narratives=NARRATIVE.replace("It leads.", "It has 12."),
    )

    assert good.reason == "ok" and good.report_coverage == 1.0
    assert good.report_tokens == 0 and good.narrative == "model"  # replayed
    # One recorded answer, then nothing usable.
    assert invented.reason.startswith("narrative (source, rejected, warnings)")


def test_a_golden_report_is_compared_and_updated(db_url, tmp_path, monkeypatch):
    monkeypatch.setattr(agent_run, "GOLDEN_REPORTS", tmp_path)
    golden = tmp_path / "top.md"
    golden.write_text("old")
    want = 'narrative = "model"\ngolden = "top.md"\n'

    assert reported(db_url, tmp_path, want).reason == "report differs from top.md"
    assert golden.read_text() == "old"
    assert reported(db_url, tmp_path, want, update=True).passed
    assert "<id-1>" in golden.read_text() and "<time>" in golden.read_text()
    # Another run has other ids and times, and still matches.
    assert reported(db_url, tmp_path, want).passed


def test_a_missing_or_unsourced_report_fails(db_url, tmp_path, monkeypatch):
    assert agent_run.score_report(None, None) == "a completed run has no report"

    monkeypatch.setattr(agent_run, "_coverage", lambda report: 0.5)
    result = reported(db_url, tmp_path, 'narrative = "model"\n')

    assert result.reason == "only 50% of the report's numbers come from metrics"


def test_a_case_can_extend_an_earlier_one(tmp_path):
    path = tmp_path / "cases.toml"
    path.write_text(
        COMPUTED + '\n[[cases]]\nid = "again"\nextends = "top_country"\nreplans = 1\n'
    )

    first, second = agent_run.load_agent_cases(path)

    assert (second.id, second.replans) == ("again", 1)
    assert (second.objective, second.plans) == (first.objective, first.plans)


def test_a_failed_run_reports_its_error(db_url, tmp_path):
    path = tmp_path / "cases.toml"
    path.write_text(
        '[[cases]]\nid = "a"\nobjective = "Anything at all?"\nas_of = "2025-01-01"\n'
        'plans = ["not json", "still not"]\n'
    )

    (result,) = agent_run.run(db_url, cases_path=path)

    assert result.status == "failed"
    assert result.reason.startswith("status failed (plan_invalid: The planner")


def test_live_mode_uses_the_configured_provider(db_url, cases_file, monkeypatch):
    provider = FakeProvider()
    monkeypatch.setattr(agent_run, "build_provider", lambda cfg: provider)

    results = agent_run.run(
        db_url, provider="live", cases_path=cases_file, case_ids=["no_marketing_data"]
    )

    # The fake plans "ask the objective" and answers with its own SQL.
    assert [r.id for r in results] == ["no_marketing_data"]
    assert provider.closed


def test_main_gates_on_accuracy(db_url, tmp_path, capsys):
    path = tmp_path / "cases.toml"
    path.write_text(
        '[[cases]]\nid = "a"\nobjective = "Anything at all?"\nas_of = "2025-01-01"\n'
    )

    assert agent_run.main(["--database-url", db_url, "--cases-file", str(path)]) == 1
    assert "below --min-accuracy" in capsys.readouterr().out
    assert agent_run.summarise([])["accuracy"] == 0.0


def test_main_needs_a_database(monkeypatch):
    monkeypatch.delenv("EVAL_DATABASE_URL", raising=False)

    with pytest.raises(SystemExit):
        agent_run.main([])


def test_the_cases_file_is_valid_toml():
    tomllib.loads(agent_run.AGENT_CASES.read_text())


# ---------------------------------------------------------------------------
# People in the loop (HITL-1, HITL-2)
# ---------------------------------------------------------------------------

OVERSIGHT = f"""
[[cases]]
id = "asks"
objective = "How is each country doing?"
as_of = "2025-12-31"
asks = ["metric", "segment"]
answers = ["Customers"]

[[cases.plans]]
questions = [
  {{ about = "metric", text = "By what?", options = ["Customers", "Orders"] }},
  {{ about = "segment", text = "Which countries?", options = ["All", "Kenya"] }},
]
steps = []

[[cases.plans]]
objective_restated = "Customers per country."

[[cases.plans.steps]]
id = "s1"
tool = "ask_data"
question = "Customers per country"
expects = {{ segment = "country", measure = "customers" }}
depends_on = []

[cases.sql]
"Customers per country" = ["{PER_COUNTRY}"]

[[cases.evidence]]
roles = ["measure", "segment"]
sql = "{PER_COUNTRY}"

[[cases]]
id = "approved"
extends = "customers"
plan_approval = true
decisions = ["approve"]

[[cases]]
id = "rejected"
extends = "customers"
approval_token_threshold = 1
decisions = ["reject"]
status = "cancelled"
evidence = []
"""


def oversight_cases(tmp_path, old="", new=""):
    customers = CASES.split("[[cases]]")[1].replace(
        "customers_per_country", "customers"
    )
    text = f"[[cases]]{customers}{OVERSIGHT}"
    assert old in text
    path = tmp_path / "oversight.toml"
    path.write_text(text.replace(old, new) if old else text)
    return path


def test_the_harness_answers_and_decides(db_url, tmp_path):
    results = agent_run.run(db_url, cases_path=oversight_cases(tmp_path))

    assert [(r.id, r.reason) for r in results] == [
        ("customers", "ok"),
        ("asks", "ok"),
        ("approved", "ok"),
        ("rejected", "ok"),
    ]
    assert [(r.asked, r.approvals) for r in results] == [
        ([], 0),
        (["metric", "segment"], 0),
        ([], 1),
        ([], 1),
    ]


@pytest.mark.parametrize(
    "case, old, new, reason",
    [
        (
            "asks",
            'asks = ["metric", "segment"]\nanswers = ["Customers"]',
            "",
            "asked about ['metric', 'segment'], expected []",
        ),
        (
            "approved",
            'plan_approval = true\ndecisions = ["approve"]',
            "plan_approval = true",
            "1 approvals, expected 0",
        ),
    ],
)
def test_asking_or_waiting_needlessly_fails(db_url, tmp_path, case, old, new, reason):
    path = oversight_cases(tmp_path, old, new)

    (result,) = agent_run.run(db_url, cases_path=path, case_ids=[case])

    assert (result.status, result.reason) == ("cancelled", reason)
