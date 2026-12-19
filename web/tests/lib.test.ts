import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  api,
  ApiError,
  browser,
  type Metric,
  type Plan,
  type Report,
  type Step,
} from "@/lib/api";
import { answerChart, inOrder, themed } from "@/lib/chart";
import { dayText, timeLeft, timeText, today } from "@/lib/dates";
import { derivation } from "@/lib/derivation";
import { follow, progress } from "@/lib/runs";
import { leadChart, segmentFirst } from "@/lib/report";
import { cellText, chartColumns, columnsOf, type Row } from "@/lib/table";
import { metric } from "./data";

describe("cells", () => {
  it.each([
    ["1234567.50", "revenue", "1,234,567.50"],
    ["-1234", "change", "-1,234"],
    ["0.12345678", "rate", "0.12345678"],
    [99999999999, "total", "99,999,999,999"],
    [1e21, "total", "1e+21"],
    [2025, "year", "2025"],
    [12345, "customer_id", "12345"],
    ["2025-07", "month", "2025-07"],
    ["0712 345", "phone", "0712 345"],
    [null, "x", "—"],
    [true, "x", "yes"],
    [false, "x", "no"],
    [{ a: 1 }, "x", '{"a":1}'],
  ])("shows %o of %s as %s", (value, column, text) => {
    expect(cellText(value, column)).toBe(text);
  });

  it("knows a numeric column by its values", () => {
    const rows = [
      { a: null, b: "1.5", c: "x", d: null },
      { a: 2, b: 3, c: "1", d: null },
    ];
    expect(columnsOf(rows).map((c) => c.numeric)).toEqual([true, true, false, false]);
    expect(columnsOf([])).toEqual([]);
  });
});

describe("the chart of an answer", () => {
  const rows = [
    { id: 1, country: "Kenya", revenue: "5.50" },
    { id: 2, country: "Uganda", revenue: "3" },
  ];

  it("pairs a label with a measure", () => {
    expect(chartColumns(rows)).toEqual({ label: "country", measure: "revenue" });
    expect(
      chartColumns([
        { year: 2024, n: 1 },
        { year: 2025, n: 2 },
      ]),
    ).toEqual({ label: "year", measure: "n" });
  });

  it.each([
    ["one row", rows.slice(0, 1)],
    ["no measure", [{ a: "x" }, { a: "y" }]],
    ["no label", [{ n: 1 }, { n: 2 }]],
    [
      "only flags",
      [
        { a: "x", on: true },
        { a: "y", on: false },
      ],
    ],
    [
      "several rows per label",
      [
        { a: "x", n: 1 },
        { a: "x", n: 2 },
      ],
    ],
    ["too many rows", Array.from({ length: 51 }, (_, n) => ({ a: `x${n}`, n }))],
  ])("isn't drawn for %s", (_why, data) => {
    expect(chartColumns(data)).toBeNull();
  });

  const shown = (data: Row[]) => inOrder(data, "a", "n").map((r) => r.n);
  it.each([
    ["largest first", ["x", 1, "y", 5, "z", 3], [5, 3, 1]],
    ["as the query ranked them", ["x", 1, "y", 3, "z", 5], [1, 3, 5]],
    ["by time", ["2025-03", 1, "2025-01", 5, "2025-02", 3], [5, 3, 1]],
  ])("has its rows %s", (_why, pairs, order) => {
    const data = [0, 2, 4].map((i) => ({ a: pairs[i], n: pairs[i + 1] }));
    expect(shown(data)).toEqual(order);
  });

  it("is a line over time, and bars otherwise", () => {
    const months = ["2025-01", "2025-02", "2025-03"].map((m, n) => ({ m, n }));
    expect(answerChart(months, "m", "n")).toHaveProperty("layer");
    expect(answerChart(months.slice(1), "m", "n")).toMatchObject({
      mark: { type: "bar" },
    });
    expect(
      answerChart([...rows, { country: null, revenue: null }], "country", "revenue"),
    ).toMatchObject({
      description: "Bar chart: Revenue by country. The table has the values.",
      data: {
        values: [{ label: "Kenya", value: 5.5 }, {}, { label: "—", value: null }],
      },
    });
  });

  it("takes the page's colours, and leaves the data alone", () => {
    const spec = {
      title: "T",
      data: { values: [{ c: "#257de0" }] },
      mark: { color: "#257DE0", stroke: "#ffffff", size: 3 },
      range: ["#f47230", "#123456"],
    };
    const dark = themed(spec, true);
    expect(dark).toMatchObject({
      title: null,
      data: spec.data,
      mark: { color: "#3d8bea", stroke: "#17181f", size: 3 },
      range: ["#e8632a", "#123456"],
    });
    expect(themed(spec, false)).toMatchObject({ mark: spec.mark, range: spec.range });
    expect("title" in themed({}, false)).toBe(false);
  });
});

describe("where a figure comes from", () => {
  it.each<[Partial<Metric>, ReturnType<typeof derivation>]>([
    [
      {},
      {
        what: "Percentage change in revenue for Uganda from 2025-07 to 2025-12",
        exact: "-83.3333%",
        how: "Divided by revenue in 2025-07, 5,190.00.",
      },
    ],
    [
      {
        name: "total",
        unit: "measure",
        value: "1234.50",
        denominator: null,
        comparison_period: null,
        period: "2025-07/2025-12",
        segment: null,
      },
      { what: "Total revenue in 2025-07 to 2025-12", exact: "1,234.50", how: null },
    ],
    [
      {
        name: "value",
        op: "rank",
        unit: "measure",
        value: "0",
        denominator: null,
        comparison_period: null,
        period: null,
      },
      {
        what: "Revenue for Uganda",
        exact: "0",
        how: "Picked by ranking the figures of an earlier step.",
      },
    ],
    [
      {
        name: "spread",
        value: null,
        undefined: "zero_denominator",
        denominator: null,
        comparison_period: null,
        period: null,
        segment: null,
      },
      {
        what: "Spread revenue",
        exact: "Not defined",
        how: "It has no value because it would divide by zero.",
      },
    ],
    [
      {
        value: null,
        undefined: "new_reason",
        denominator: null,
        comparison_period: null,
        period: null,
        segment: null,
      },
      {
        what: "Percentage change in revenue",
        exact: "Not defined",
        how: "It has no value because new_reason.",
      },
    ],
  ])("%o", (change, expected) => {
    expect(derivation({ ...metric, ...change })).toEqual(expected);
  });
});

it("writes dates in UTC", () => {
  expect(dayText("2025-12-31")).toBe("31 Dec 2025");
  expect(timeText("2026-01-02T23:59:10Z")).toBe("2 Jan 2026, 23:59 UTC");
  expect(today()).toMatch(/^\d{4}-\d\d-\d\d$/);
});

it("says how long is left", () => {
  const now = Date.parse("2026-01-02T10:00:00Z");
  expect(timeLeft("2026-01-02T13:59:30Z", now)).toBe("4 h 0 min");
  expect(timeLeft("2026-01-02T10:00:20Z", now)).toBe("1 min");
  expect(timeLeft("2026-01-02T10:00:00Z", now)).toBeNull();
});

it("describes a plan's steps and how far each is", () => {
  const step = (id: string, tool: string, input: object) => ({
    id,
    tool,
    input,
    depends_on: [],
  });
  const plan = {
    steps: [
      step("s0", "get_scope", {}),
      step("s1", "ask_data", { question: "Revenue per month" }),
      step("s2", "compute", {
        op: "period_change",
        input: "s1",
        from_period: "2025-07",
        to_period: "2025-12",
      }),
      step("s3", "compute", { op: "total", input: "s1", from_period: "2025-07" }),
      step("s4", "ask_data", {}),
      step("s5", "compute", { op: "new_op", by: "size" }),
      step("s6", "compute", { op: "rank", by: "pct_change" }),
      step("s7", "compute", {}),
    ],
  } as unknown as Plan;
  const steps = [
    { step_id: "s0", status: "completed", error: null },
    {
      step_id: "s1",
      status: "failed",
      error: { code: "x", message: "No such column." },
    },
  ] as unknown as Step[];
  expect(progress(plan, steps).map((s) => [s.text, s.state, s.error])).toEqual([
    ["Read which data may be used", "completed", null],
    ["Revenue per month", "failed", "No such column."],
    ["Work out the change from 2025-07 to 2025-12", "waiting", null],
    ["Add up the results from 2025-07 to the end", "waiting", null],
    ["", "waiting", null],
    ["Compute new op by size", "waiting", null],
    ["Rank the results by percentage change", "waiting", null],
    ["Compute ", "waiting", null],
  ]);
  expect(progress(null, [])).toEqual([]);
});

it("says in short what a step produced", () => {
  const made = (over: Partial<Metric>[], output: object = {}, status = "completed") =>
    progress(
      { steps: [{ id: "s2", tool: "compute", input: {} }] } as unknown as Plan,
      [{ step_id: "s2", status, output, error: null }] as unknown as Step[],
      over.map((o) => ({ ...metric, ...o })),
    )[0]!.result;
  expect(made([], { row_count: 1 })).toBe("1 row");
  expect(made([])).toBeNull();
  expect(made([{}], {}, "running")).toBeNull();
  // The change, not the two values it is between.
  expect(made([{ name: "value", unit: "measure" }, {}])).toBe("Uganda -83.3%");
  const total = { name: "total", unit: "measure", segment: null, value: "1234.567" };
  expect(made([total])).toBe("1,234.57");
  const share = { name: "share", value: "20" };
  expect(made(Array(6).fill(share))).toBe(
    "Uganda 20%, Uganda 20%, Uganda 20%, Uganda 20% and 2 more",
  );
});

describe("the chart under a report's summary", () => {
  const chart = (title: string, ...ids: string[]) => ({
    type: "chart",
    title,
    spec: { data: { values: ids.map((id) => ({ trace: { id } })) } },
  });
  const lead = (...blocks: object[]) =>
    leadChart([{ key: "data", title: "", blocks }] as unknown as Report["sections"])
      ?.title;
  const finding = { type: "finding", statement: [{ ref: null }, { ref: "m2" }] };

  it("draws the first finding's figures, or is the first there is", () => {
    expect(lead(chart("a", "m1"), chart("b", "m1", "m2"), finding)).toBe("b");
    expect(lead(chart("a"), { ...chart("b"), spec: {} })).toBe("a");
    expect(lead(finding)).toBeUndefined();
  });
});

describe("calls to the API", () => {
  const answer = vi.fn<(request: Request) => Promise<Response>>();
  beforeEach(() => {
    answer.mockReset();
    vi.stubGlobal("fetch", answer);
  });
  afterEach(() => window.history.replaceState(null, "", "/"));
  const error = async (body: unknown, init: ResponseInit) => {
    answer.mockResolvedValueOnce(Response.json(body, init));
    return api.runs().then(
      () => {
        throw new Error("no error");
      },
      (e: ApiError) => e,
    );
  };

  it("keep an error's message, code and request id", async () => {
    const failed = await error(
      { detail: "No.", code: "c", request_id: "r" },
      { status: 400 },
    );
    expect(failed).toMatchObject({
      message: "No.",
      code: "c",
      requestId: "r",
      status: 400,
    });
    expect((await error(null, { status: 500 })).message).toBe(
      "The service failed (HTTP 500).",
    );
    expect(
      (
        await error(
          { detail: "Slow down." },
          { status: 429, headers: { "retry-after": "7" } },
        )
      ).message,
    ).toBe("Slow down. Try again in 7 s.");
    const invalid = {
      detail: "Invalid request.",
      errors: [{ msg: "Value error, Too vague" }, {}, { msg: "Too short" }],
    };
    expect((await error(invalid, { status: 422 })).message).toBe(
      "Too vague; Too short",
    );
  });

  it("say when the app can't be reached", async () => {
    answer.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(api.runs()).rejects.toMatchObject({ status: 0 });
  });

  it("go to sign in when the session has ended, and come back", async () => {
    const go = vi.spyOn(browser, "go").mockImplementation(() => {});
    window.history.replaceState(null, "", "/investigations?objective=x");
    await error({ detail: "Ended", code: "signed_out" }, { status: 401 });
    expect(go).toHaveBeenCalledWith("/sign-in?next=%2Finvestigations%3Fobjective%3Dx");
  });

  it("make a report that isn't stored yet, but hide no other error", async () => {
    answer.mockResolvedValueOnce(
      Response.json({ code: "report_not_found" }, { status: 404 }),
    );
    answer.mockResolvedValueOnce(Response.json({ sections: [] }, { status: 201 }));
    expect(await api.report("r", "executive")).toEqual({ sections: [] });
    expect(answer.mock.calls.map(([r]) => r.method)).toEqual(["GET", "POST"]);
    answer.mockResolvedValueOnce(
      Response.json({ code: "run_not_found" }, { status: 404 }),
    );
    await expect(api.report("r", "executive")).rejects.toMatchObject({
      code: "run_not_found",
    });
  });

  it("read a run again only when something happened", async () => {
    const seen = { after: 4, run: {}, plan: null, steps: [] } as unknown as Awaited<
      ReturnType<typeof follow>
    >;
    answer.mockResolvedValueOnce(Response.json({ events: [], next_after: 4 }));
    expect(await follow("r", seen)).toBe(seen);
    expect(answer).toHaveBeenCalledTimes(1);
  });
});

describe("a figure's rows", () => {
  const rows = [
    { country: "Kenya", m: 1 },
    { country: "Uganda", m: 2 },
    { country: null, m: 3 },
    { country: "Uganda", m: 4 },
  ];

  it("come first, in their order", () => {
    expect(segmentFirst(rows, "country", "Uganda")).toEqual({
      rows: [rows[1], rows[3], rows[0], rows[2]],
      matched: 2,
    });
  });

  it("include the empty segment, named as the server names it", () => {
    expect(segmentFirst(rows, "country", "(none)").rows[0]).toBe(rows[2]);
  });

  it("leave the order alone without a segment or a match", () => {
    for (const [column, segment] of [
      [undefined, "Uganda"],
      ["country", null],
      ["country", "Chad"],
    ] as const) {
      expect(segmentFirst(rows, column, segment)).toEqual({ rows, matched: 0 });
    }
  });
});
