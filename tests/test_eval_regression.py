"""
The nightly agent evaluation's rates, comparison and thresholds (agent
backlog EVAL-4).
"""

import json

import pytest
from evals import agent_run
from evals import run as runner
from evals.regression import Thresholds, compare, percentile, regressions, share


@pytest.fixture()
def db_url(tmp_path):
    return f"sqlite:///{tmp_path / 'eval.db'}"


def result(case_id, passed, tokens=10, seconds=1.0):
    return {
        "id": case_id,
        "passed": passed,
        "input_tokens": tokens,
        "output_tokens": 0,
        "seconds": seconds,
    }


def test_rates():
    assert share(1, 3) == 0.3333 and share(0, 0) is None
    values = [5.0, 1.0, 4.0, 2.0, 3.0]
    assert percentile(values, 0.5) == 3.0 and percentile(values, 0.95) == 5.0
    assert percentile([], 0.5) is None


def test_comparison_covers_the_questions_asked_both_ways():
    baseline = [result("a", True), result("b", True), result("c", False)]
    agent = [
        result("a", True, 30, 3.0),
        result("b", False, 50, 5.0),
        result("c", True, 40, 4.0),
        result("new", True),
    ]

    compared = compare(baseline, agent)

    assert compared == {
        "questions": 3,
        "pipeline": {
            "accuracy": 0.6667,
            "tokens_per_question": 10.0,
            "p50_seconds": 1.0,
        },
        "agent": {"accuracy": 0.6667, "tokens_per_question": 40.0, "p50_seconds": 4.0},
        "only_pipeline": ["b"],
        "only_agent": ["c"],
    }


LIMITS = Thresholds(
    {"min_task_success": 0.6, "max_replan_rate": 0.5}, {"max_accuracy_drop": 0.1}
)


@pytest.mark.parametrize(
    "summary, missed",
    [
        ({"task_success": 0.6, "replan_rate": 0.5}, []),
        ({"task_success": 0.59, "replan_rate": 0}, ["task_success is 0.59, min 0.6"]),
        ({"task_success": 1, "replan_rate": 0.6}, ["replan_rate is 0.6, max 0.5"]),
        ({"task_success": None, "replan_rate": 0}, ["task_success is None, min 0.6"]),
    ],
)
def test_thresholds(summary, missed):
    assert regressions(LIMITS, summary, None) == missed


@pytest.mark.parametrize(
    "pipeline, agent, problem",
    [(0.9, 0.8, None), (0.9, 0.7, "more than 0.1 worse"), (None, None, "no golden")],
)
def test_the_agent_may_not_be_much_worse_than_the_pipeline(pipeline, agent, problem):
    comparison = {"pipeline": {"accuracy": pipeline}, "agent": {"accuracy": agent}}
    summary = {"task_success": 1, "replan_rate": 0}

    missed = regressions(LIMITS, summary, comparison)

    assert [problem in m for m in missed] == ([True] if problem else [])


def test_the_real_thresholds_limit_what_the_summary_has():
    limits = Thresholds.load()

    assert regressions(limits, agent_run.summarise([]), None)  # nothing was run


def write(path, text):
    path.write_text(text)
    return str(path)


def test_the_nightly_run_compares_and_reports(db_url, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    monkeypatch.setenv("LLM_PLAN_MODEL", "planner-model")
    baseline, report = tmp_path / "baseline.json", tmp_path / "agent.json"
    assert runner.main(["--database-url", db_url, "--report", str(baseline)]) == 0
    cases = write(
        tmp_path / "cases.toml",
        """
[[cases]]
id = "nothing_to_say"
objective = "What did marketing cost?"
as_of = "2025-12-31"
limitation = true

[[cases.plans]]
limitation = "There is no marketing data."
steps = []
""",
    )
    limits = write(
        tmp_path / "limits.toml",
        "[agent]\nmin_task_success = 1.0\nmin_finding_correctness = 0.5\n"
        "[baseline]\nmax_accuracy_drop = 0.0\n",
    )
    argv = ["--database-url", db_url, "--cases-file", cases, "--thresholds", limits]

    code = agent_run.main([*argv, "--baseline", str(baseline), "--report", str(report)])

    written = json.loads(report.read_text())
    # The case expects no finding, so there is nothing to be correct about.
    assert code == 1
    assert written["regressions"] == ["finding_correctness is None, min 0.5"]
    assert "REGRESSION  finding_correctness" in capsys.readouterr().out
    assert (written["version"], written["commit"]) == (1, "abc123")
    assert written["models"]["plan"] == "planner-model" != written["models"]["sql"]
    assert written["baseline"]["questions"] == len(runner.load_cases())
    assert written["baseline"]["agent"]["accuracy"] == 1.0
    assert written["summary"]["task_success"] == 1.0


def test_a_golden_question_answered_wrongly_is_listed(
    db_url, tmp_path, capsys, monkeypatch
):
    baseline = tmp_path / "baseline.json"
    runner.main(["--database-url", db_url, "--report", str(baseline)])
    wrong = [c for c in agent_run.golden_cases() if c.id == "customer_count"]
    question = agent_run.normalise_question(wrong[0].objective)
    wrong[0].sql[question] = ("SELECT 999 AS n FROM customers LIMIT 1",)
    monkeypatch.setattr(agent_run, "golden_cases", lambda: wrong)
    limits = write(
        tmp_path / "limits.toml", "[agent]\n[baseline]\nmax_accuracy_drop = 0.5\n"
    )
    cases = write(tmp_path / "none.toml", "cases = []")
    argv = ["--database-url", db_url, "--cases-file", cases, "--thresholds", limits]

    assert agent_run.main([*argv, "--baseline", str(baseline)]) == 1

    out = capsys.readouterr().out
    assert "customer_count" in out and "no evidence has the expected rows" in out
    assert "more than 0.5 worse" in out


def test_meeting_every_threshold_passes(db_url, tmp_path):
    limits = write(tmp_path / "l.toml", "[agent]\nmax_replan_rate = 9\n[baseline]\n")
    cases = write(
        tmp_path / "c.toml",
        """
[[cases]]
id = "wrong"
objective = "What did marketing cost?"
as_of = "2025-12-31"
""",
    )

    assert (
        agent_run.main(
            ["--database-url", db_url, "--cases-file", cases, "--thresholds", limits]
        )
        == 0
    )
