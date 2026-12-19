# Evaluation harness

Golden questions against a seeded shop database, run through the real
query pipeline and scored on the **rows returned**, not the SQL text
(audit FEAT-8). It is how changes to prompts, models, the semantic
context or self-correction are measured rather than guessed.

| File | What it holds |
|---|---|
| [`golden.toml`](golden.toml) | The cases: a question, a reference query, and whether row order matters |
| [`dataset.py`](dataset.py) | The shop schema (with `COMMENT`s) and its deterministic data: 128 orders over 2025, with a planted story (below) |
| [`facts.toml`](facts.toml), [`facts.py`](facts.py) | Reference queries for the planted story: the known answers that agent evaluations score against |
| [`context.toml`](context.toml) | The glossary and examples used as semantic context |
| [`replay.toml`](replay.toml) | Recorded model answers for the deterministic run |
| [`scoring.py`](scoring.py) | Result comparison |
| [`run.py`](run.py) | The runner (`python -m evals.run --help`) |
| [`agent_cases.toml`](agent_cases.toml), [`agent_run.py`](agent_run.py) | Analysis-run cases and their runner (below) |
| [`golden_reports/`](golden_reports) | The Markdown reports two of those runs must produce |
| [`narrative_review.md`](narrative_review.md) | Rubric and log for the human review of narrative quality, once per release |

## Running it

Both modes need a **writable** database in `EVAL_DATABASE_URL`. The data
is (re)seeded on every run into schema `aibi_eval` on Postgres (or the
main database on SQLite).

```bash
export EVAL_DATABASE_URL=postgresql+psycopg2://test_user:test_pwd@localhost:5433/ai_bi_db

make eval-replay   # recorded answers: deterministic, free, must score 100%
make eval          # the real model (OPENAI_API_KEY, LLM_SQL_MODEL); writes eval-report.json
```

- **CI** runs `make eval-replay` on every PR, against the Postgres service.
  It checks the pipeline (guard, row cap, execution, self-correction) and
  the scoring, not a model. Two recorded answers fail on the first try (an
  unknown column, an out-of-scope table) and must be fixed by
  self-correction.
- **Nightly** ([`.github/workflows/eval.yaml`](../.github/workflows/eval.yaml))
  runs `make eval` against the real model and uploads the report. It fails
  below 80% accuracy (`EVAL_MIN_ACCURACY`), and skips until the repository
  has an `OPENAI_API_KEY` secret.

To measure what a feature is worth, run with it off and compare:

```bash
uv run python -m evals.run --provider live --self-correction-attempts 0   # without FEAT-2
uv run python -m evals.run --provider live --no-semantic-context          # without FEAT-3
uv run python -m evals.run --provider live --case revenue_by_country      # one case
```

## Scoring

A case passes when the pipeline's rows match the reference query's:

- values are normalised (numbers rounded to 2 decimals, dates as ISO
  strings, strings stripped);
- column names and order don't matter, and extra columns are tolerated
  (`SELECT id, name` answers "which products?");
- row order matters only for cases marked `ordered = true` (top-N
  questions).

## Adding a case

1. Add a `[[cases]]` entry to `golden.toml`: an `id`, the `question`, a
   portable reference `sql` (it also runs on SQLite in the unit tests, so
   avoid dialect-specific functions), and `ordered = true` if order is part
   of the answer.
2. Add a recorded answer under `[answers]` in `replay.toml`. It doesn't
   have to match the reference SQL, only its result.
3. `make eval-replay` must still score 100%.

If a question needs data the shop doesn't have, extend `dataset.py`; the
reference queries recompute their expected rows on every run.

## Analysis runs

`agent_cases.toml` holds objectives for the agent (agent backlog EVAL-1,
EVAL-2).
Each runs as a real analysis run, executed inline: the planner, plan
validation, the tools, the result contract, evidence and re-planning all
run, against the seeded shop. A case checks the run's final status, how
many times it re-planned, whether it reported a limitation, and each piece
of evidence: the roles its columns play and its rows, against a reference
query (`sql`, or a `fact` from `facts.toml`) with the scoring above.
Findings are scored on what they claim: the topic, the headline metric,
its segment and its value (to 2 decimals) against a known answer, and
that they passed validation. Wording is never scored.

```bash
make eval-agent-replay   # recorded plans and SQL: deterministic, must score 100%
make eval-agent          # the real model (LLM_PLAN_MODEL, LLM_SQL_MODEL)
```

In replay, the planner's answers come from the case's `plans` in order,
and SQL generation's from its `sql` table, keyed by the sub-question's
first line, so a contract retry (which appends why the last answer didn't
fit) takes the next recorded answer. The cases cover a two-question plan,
a three-step plan that starts with `describe_scope`, a result with the
wrong shape fixed by the rephrase, a re-plan after a query that kept
failing, an objective the data can't answer, and five that compute: the
milestone question (the largest decline), the fastest-growing category,
revenue shares, a total over a series with a missing month (which must say
so), and a follow-up question when the first query missed a period.

### Questions and approvals

A case can say that the run must wait for a person, and what they reply:

```toml
asks = ["metric", "period"]   # what it must ask about; default: nothing
answers = ["Revenue", "2025"] # one per question
plan_approval = true          # as in the API request
approval_token_threshold = 1  # AGENT_APPROVAL_TOKEN_THRESHOLD for this case
decisions = ["approve"]       # or "reject", one per approval expected
```

Asking when `asks` is empty fails the case, as does not asking when it
isn't, so a live run measures both guessing and needless questions.

### Reports

Every completed run must have a report in which each number is a metric's
(`report_coverage`, 100%), in replay and live. In replay, a case can also
record the narrator's answers (`narratives`, in order) and say what must
come of them:

```toml
[cases.report]
narrative = "template"        # who wrote the prose in the end
rejected = ["number"]         # the problems found in rejected answers
golden = "template_only.md"   # compared after ids and times are replaced
```

Five cases extend another one (`extends = "<id>"`) with a narrator that
misbehaves: it invents a number, cites a metric it wasn't given, claims a
cause, describes one country with another's figure, or drops a caveat.

After an intended change to a report's wording or layout, rewrite the
golden files and review the diff:

```bash
uv run python -m evals.agent_run --provider replay --update-golden
```

The output lists, per run, who wrote the prose, warnings, report tokens
and the run's time. Whether the prose is any good is judged by a person
with [`narrative_review.md`](narrative_review.md), never by a model.

The cases use Postgres date functions, so they need a Postgres
`EVAL_DATABASE_URL` (`make test-postgres` and CI run them);
`tests/test_agent_evals.py` runs the same machinery on SQLite with a small
portable cases file.

### Nightly

The nightly workflow runs `make eval-agent` against the real model, after
the golden questions, and uploads `eval-agent-report.json` (kept 90 days,
with a `version`, the commit and the models). Its `summary` has, over all
cases:

| Field | Meaning |
| ----- | ------- |
| `task_success` | Cases that passed |
| `finding_correctness` | Expected findings the runs had, with the right value |
| `evidence_coverage` | Expected query results the runs had, in any order |
| `report_coverage` | The worst report's share of numbers that come from metrics |
| `replan_rate` | Re-plans per run |
| `tokens_per_run`, `p50_seconds`, `p95_seconds` | What a run takes |

It then asks every golden question again as an analysis run and compares
accuracy, tokens and time with the single-question pipeline's report of the
same night (`baseline`). A question counts as answered when some evidence
has the reference query's rows.

The run fails when a limit in [`thresholds.toml`](thresholds.toml) is
missed. **Those limits are starting points**: there has been no live run to
set them by yet.

## Latest results

As of 2026-12-18 (v2.0.0):

| Run | Provider | Result |
| --- | --- | --- |
| Golden questions (`make eval-replay`) | recorded answers | 14/14 (100%), 16 model calls |
| Analysis runs (`make eval-agent-replay`) | recorded plans and SQL | 20/20 (100%), 71 model calls; 6 reports in the model's words, 1 with a warning |
| Golden questions, live (`make eval`) | real model | not run yet |
| Analysis runs, live (`make eval-agent`) | real model | not run yet |

The recorded runs say the pipeline, the runner, the checks and the scoring
work: given these model answers, every case ends as it should. They say
nothing about how often a real model gives such answers. The nightly
workflow measures that, and has been skipping ("OPENAI_API_KEY secret not
set") because there is no funded account. Once there is, its first report
replaces the two "not run yet" rows, and its numbers set
[`thresholds.toml`](thresholds.toml).

## The planted story

The shop's 2025 orders are generated so multi-step analyses have known
answers (agent backlog BASE-3):

- Uganda's completed revenue falls every month from July to December
  (5 190 to 865, −83.3 %): the largest decline. Tanzania falls less;
  Kenya grows.
- Home is the fastest-growing category from July to December (+900 %).
- Tanzania has no completed order in April (a gap in the monthly series).
- Cancelled and pending decoys would reverse these if a query counted
  them.

`facts.toml` computes each answer with a reference query, and
`tests/test_evals.py` fails if a data change breaks the story. To change
it, edit `ORDERS_PER_MONTH`, `BASKET` or `DECOYS` in `dataset.py` and
update the asserted numbers in the tests.
