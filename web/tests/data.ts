import type { Answer, Evidence, Metric, Report, Run } from "@/lib/api";
import { RUN_ID } from "./server";

/** What the API's own hostile-text tests use (RPT-5), and more of the kind. */
export const HOSTILE = [
  '<img src=x onerror="alert(1)">',
  "<script>alert(1)</script>",
  "[click](javascript:alert(1))",
  '"><svg onload=alert(1)>',
  "{{constructor.constructor('alert(1)')()}}",
];

export const answer: Answer = {
  question: "Revenue by country?",
  sql: "SELECT country, revenue FROM t",
  result: [
    { country: "Kenya", revenue: "51230.00" },
    { country: "Uganda", revenue: "34670.00" },
  ],
  explanation: "Kenya leads.",
  assumptions: ["Completed orders only."],
  truncated: false,
  source: "database",
  executed_at: "2026-01-02T10:00:00Z",
  next_cursor: null,
} as unknown as Answer;

export const run: Run = {
  id: RUN_ID,
  status: "completed",
  objective: "Which country fell most?",
  as_of: "2025-12-31",
  created_at: "2026-01-02T10:00:00Z",
  cancel_requested: false,
  error: null,
} as unknown as Run;

export const metric: Metric = {
  id: "m1",
  step_id: "s2",
  op: "pct_change",
  name: "pct_change",
  measure: "revenue",
  params: {},
  segment: "Uganda",
  period: "2025-12",
  comparison_period: "2025-07",
  unit: "percent",
  value: "-83.3333",
  undefined: null,
  denominator: { label: "revenue in 2025-07", value: "5190.00" },
  source_metric_id: null,
  evidence_ids: ["e1"],
  caveats: [{ code: "partial", message: "December may be incomplete." }],
} as unknown as Metric;

export const evidence: Evidence = {
  id: "e1",
  question: "Revenue per country per month",
  sql: "SELECT 1",
  rows: Array.from({ length: 18 }, (_, n) => ({ month: `2025-${n}`, revenue: n })),
  row_count: 18,
  assumptions: ["Completed orders only."],
  executed_at: "2026-01-02T10:00:00Z",
  source: "cache",
  truncated: true,
} as unknown as Evidence;

const text = (value: string) => ({ kind: "text", text: value, ref: null });

/** A report with every kind of block; ``words`` is put wherever text goes. */
export function reportOf(words: string): Report {
  return {
    metadata: {
      as_of: "2025-12-31",
      client_id: "c",
      evidence: [{ id: "e1", label: "E1" }],
      freshness: {
        newest: "2026-01-02T10:00:00Z",
        oldest: "2026-01-02T10:00:00Z",
        cached_results: 0,
      },
      generated_at: "2026-01-02T10:01:00Z",
      models: { narrate: "a-model" },
      narrative: { source: "model" },
      run_id: RUN_ID,
    },
    sections: [
      {
        key: "summary",
        title: "Summary",
        blocks: [
          {
            type: "paragraph",
            spans: [
              text(words),
              { kind: "metric", text: "-83.3%", ref: "m1" },
              { kind: "data", text: words, ref: null },
              { kind: "evidence", text: "E1", ref: "e1" },
            ],
          },
          { type: "list", title: words, items: [[text(words)]] },
          {
            type: "finding",
            id: "f1",
            title: [text(words)],
            statement: [text(words)],
            caveats: [words],
          },
          {
            type: "table",
            title: words,
            columns: [
              { name: words, numeric: false },
              { name: "Change", numeric: true },
            ],
            rows: [
              [
                { text: words, metric_id: null },
                { text: "-83.3%", metric_id: "m1" },
              ],
            ],
            evidence: [{ kind: "evidence", text: "E1", ref: "e1" }],
            note: words,
          },
          {
            type: "chart",
            title: words,
            spec: {
              $schema: "https://vega.github.io/schema/vega-lite/v6.json",
              data: { values: [{ c: words, v: 1 }] },
              mark: "bar",
              encoding: {
                y: { field: "c", type: "nominal", title: words },
                x: { field: "v", type: "quantitative" },
              },
            },
          },
          { type: "code", title: [text(words)], language: "sql", code: words },
        ],
      },
    ],
  } as unknown as Report;
}
