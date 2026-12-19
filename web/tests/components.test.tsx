import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Ask } from "@/components/ask";
import { Chart } from "@/components/chart";
import { Investigation } from "@/components/investigation";
import { Investigations } from "@/components/investigations";
import { Nav } from "@/components/nav";
import { newQueryClient, Providers } from "@/components/providers";
import { ReportBody, ReportView } from "@/components/report";
import { ApiError } from "@/lib/api";
import { answer, evidence, HOSTILE, metric, reportOf, run } from "./data";
import { RUN_ID } from "./server";

const nav = vi.hoisted(() => ({
  push: vi.fn(),
  path: "/",
  search: new URLSearchParams(),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: nav.push }),
  usePathname: () => nav.path,
  useSearchParams: () => nav.search,
}));

type Reply = { status?: number; body: unknown } | object;
let replies: Record<string, Reply | ((request: Request) => Reply)>;
let requests: Request[];

beforeEach(() => {
  nav.push.mockReset();
  nav.path = "/";
  nav.search = new URLSearchParams();
  replies = { "GET catalogue": { tables: [], questions: [] } };
  requests = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    requests.push(request.clone());
    const path = new URL(request.url).pathname
      .replace("/api/v1/", "")
      .replace(RUN_ID, "ID");
    const found = replies[`${request.method} ${path}`];
    const reply = typeof found === "function" ? found(request) : found;
    if (!reply)
      return Response.json({ detail: `No reply to ${path}` }, { status: 500 });
    return "body" in reply
      ? Response.json(reply.body, {
          status: (reply as { status?: number }).status ?? 200,
        })
      : Response.json(reply);
  });
});

const show = (node: ReactNode) =>
  render(<QueryClientProvider client={newQueryClient()}>{node}</QueryClientProvider>);
const sent = (method: string) => requests.filter((r) => r.method === method);

describe("Ask", () => {
  async function ask(question = "Revenue by country?") {
    show(<Ask />);
    await userEvent.type(screen.getByLabelText("What do you want to know?"), question);
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  }

  it("shows the answer, what it assumed, the rows and the query", async () => {
    replies["POST query"] = { ...answer, source: "cache" };
    await ask();
    expect(await screen.findByText("Kenya leads.")).toBeVisible();
    expect(screen.getByText("Completed orders only.")).toBeVisible();
    expect(screen.getByRole("cell", { name: "51,230.00" })).toBeVisible();
    expect(screen.getByText(/2 rows/)).toBeVisible();
    expect(screen.getByText(/SELECT country/)).toBeInTheDocument();
    expect(screen.getByText(/this is a stored answer/)).toBeInTheDocument();
    expect(await sent("POST")[0]!.json()).toEqual({
      question: "Revenue by country?",
      explain: true,
    });
  });

  it("can leave the explanation out", async () => {
    replies["POST query"] = {
      ...answer,
      explanation: null,
      assumptions: undefined,
      executed_at: null,
      result: [],
    };
    show(<Ask />);
    await userEvent.click(screen.getByLabelText("Explain the result"));
    await userEvent.type(
      screen.getByLabelText("What do you want to know?"),
      "Any?{Enter}",
    );
    expect(await screen.findByText("No rows.")).toBeVisible();
    expect(await sent("POST")[0]!.json()).toMatchObject({ explain: false });
    expect(screen.getByLabelText("Explain the result")).not.toBeChecked();
  });

  it("asks nothing when there is no question", async () => {
    await ask("   ");
    expect(sent("POST")).toEqual([]);
  });

  it("offers the operator's questions, and asks the one chosen", async () => {
    replies["GET catalogue"] = {
      questions: ["Revenue by country?"],
      tables: [
        {
          name: "order_items",
          description: "Order lines.",
          columns: [{ name: "order_id" }, { name: "unit_price" }, { name: "quantity" }],
        },
      ],
    };
    replies["POST query"] = answer;
    show(<Ask />);
    expect(await screen.findByText("Order items")).toBeVisible();
    expect(screen.getByText("Order lines.")).toBeVisible();
    expect(screen.getByText("unit price, quantity")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Revenue by country?" }));
    expect(await screen.findByText("Kenya leads.")).toBeVisible();
    expect(screen.queryByText("Try one of these")).toBeNull();
  });

  it("makes up questions when the operator gave none", async () => {
    const tables = ["customers", "order_items"].map((name) => ({ name, columns: [] }));
    replies["GET catalogue"] = { questions: [], tables };
    show(<Ask />);
    expect(
      await screen.findByRole("button", { name: "How many order items are there?" }),
    ).toBeVisible();
  });

  it("keeps earlier answers below the new one until they are cleared", async () => {
    replies["POST query"] = { ...answer, result: [{ customers: 1234 }] };
    await ask("How many?");
    expect(await screen.findByText("1,234")).toBeVisible();
    expect(screen.queryByRole("table")).toBeNull();
    const field = screen.getByLabelText("What do you want to know?");
    expect(field).toHaveValue("");
    replies["POST query"] = answer;
    await userEvent.type(field, "By country?{Enter}");
    expect(await screen.findByRole("heading", { name: "By country?" })).toBeVisible();
    const titles = screen.getAllByRole("heading", { level: 2 });
    expect(titles.map((t) => t.textContent)).toEqual(["By country?", "How many?"]);
    expect(
      screen.getAllByRole("link", { name: "Investigate this further" })[0],
    ).toHaveAttribute("href", "/investigations?objective=By+country%3F");
    await userEvent.click(screen.getByRole("button", { name: "Clear these answers" }));
    expect(screen.queryByText("By country?")).toBeNull();
    expect(field).toHaveFocus();
  });

  it("keeps the question and the earlier answers when one fails", async () => {
    replies["POST query"] = answer;
    await ask();
    await screen.findByText("Kenya leads.");
    replies["POST query"] = { status: 422, body: { detail: "No.", code: "x" } };
    const field = screen.getByLabelText("What do you want to know?");
    await userEvent.type(field, "Why?{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("No.");
    expect(field).toHaveValue("Why?");
    expect(screen.getByText("Kenya leads.")).toBeVisible();
  });

  it("pages through more rows and says when the query was cut short", async () => {
    replies["POST query"] = { ...answer, truncated: true, next_cursor: "c1" };
    replies["POST query/next"] = () => ({
      ...answer,
      result: [{ country: "Tanzania", revenue: "1" }],
      truncated: true,
      next_cursor: null,
    });
    await ask();
    expect(
      await screen.findByText("Showing the first 2; there are more."),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Show more rows" }));
    expect(await screen.findByRole("cell", { name: "Tanzania" })).toBeVisible();
    expect(screen.getByRole("cell", { name: "Kenya" })).toBeVisible();
    expect(screen.getByText(/3 rows. The query matched more/)).toBeVisible();
  });

  it("keeps the rows when the next page fails", async () => {
    replies["POST query"] = {
      ...answer,
      result: answer.result.slice(0, 1),
      next_cursor: "c1",
    };
    replies["POST query/next"] = {
      status: 410,
      body: { detail: "That page has expired.", code: "x" },
    };
    await ask();
    await userEvent.click(
      await screen.findByRole("button", { name: "Show more rows" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That page has expired.",
    );
    expect(screen.getByRole("cell", { name: "Kenya" })).toBeVisible();
  });

  it("shows an error with its request id", async () => {
    replies["POST query"] = {
      status: 422,
      body: { detail: "It can’t be answered.", code: "x", request_id: "r-9" },
    };
    await ask();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "It can’t be answered.Request id: r-9",
    );
  });
});

describe("Investigations", () => {
  it("starts one, once however often it is sent", async () => {
    replies["GET runs"] = { runs: [] };
    let tries = 0;
    replies["POST runs"] = () =>
      ++tries === 1 ? { status: 503, body: { detail: "Busy." } } : run;
    show(<Investigations />);
    expect(await screen.findByText(/None yet/)).toBeVisible();
    await userEvent.type(
      screen.getByLabelText("What do you want to find out?"),
      "Why?",
    );
    fireEvent.change(screen.getByLabelText("Count back from"), {
      target: { value: "2025-12-31" },
    });
    const button = screen.getByRole("button", { name: "Investigate" });
    await userEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("Busy.");
    await userEvent.click(button);
    await waitFor(() =>
      expect(nav.push).toHaveBeenCalledWith(`/investigations/${RUN_ID}`),
    );
    await userEvent.type(
      screen.getByLabelText("What do you want to find out?"),
      " And how?",
    );
    await userEvent.click(button);
    await waitFor(() => expect(sent("POST")).toHaveLength(3));

    const keys = sent("POST").map((r) => r.headers.get("idempotency-key"));
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[0]);
    expect(await sent("POST")[0]!.json()).toEqual({
      objective: "Why?",
      as_of: "2025-12-31",
      plan_approval: false,
    });
  });

  it("can ask to see the plan first, and keeps that when started again", async () => {
    nav.search = new URLSearchParams({ objective: "Why?", approve: "plan" });
    replies["GET runs"] = { runs: [] };
    replies["POST runs"] = run;
    show(<Investigations />);
    const box = screen.getByLabelText("Let me approve the plan before it runs");
    expect(box).toBeChecked();
    const button = screen.getByRole("button", { name: "Investigate" });
    await userEvent.click(button);
    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    await userEvent.click(box);
    await userEvent.click(button);
    await waitFor(() => expect(sent("POST")).toHaveLength(2));
    const bodies = await Promise.all(sent("POST").map((r) => r.json()));
    expect(bodies.map((b) => b.plan_approval)).toEqual([true, false]);
    const keys = sent("POST").map((r) => r.headers.get("idempotency-key"));
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("lists past ones, and starts from an earlier question", async () => {
    nav.search = new URLSearchParams({ objective: "Again?", as_of: "2025-06-30" });
    replies["GET runs"] = { runs: [run, { ...run, id: "x", status: "executing" }] };
    show(<Investigations />);
    const items = await screen.findAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Completed");
    expect(items[1]).toHaveTextContent("Running the steps");
    expect(within(items[0]!).getByRole("link")).toHaveAttribute(
      "href",
      `/investigations/${RUN_ID}`,
    );
    expect(screen.getByLabelText("What do you want to find out?")).toHaveValue(
      "Again?",
    );
    expect(screen.getByLabelText("Count back from")).toHaveValue("2025-06-30");
    await userEvent.clear(screen.getByLabelText("What do you want to find out?"));
    await userEvent.type(screen.getByLabelText("What do you want to find out?"), "  ");
    await userEvent.click(screen.getByRole("button", { name: "Investigate" }));
    expect(sent("POST")).toEqual([]);
  });

  it("shows what each found, and narrows the list", async () => {
    replies["GET runs"] = {
      runs: [
        { ...run, id: "a", headline: "Revenue for Uganda fell by 83.3%." },
        { ...run, id: "b", objective: "Orders?", status: "failed", headline: null },
        { ...run, id: "c", objective: "Costs?", status: "planning", headline: null },
      ],
    };
    show(<Investigations />);
    const search = await screen.findByLabelText("Search investigations");
    const shown = () => screen.queryAllByRole("listitem").map((i) => i.textContent);
    expect(shown()[0]).toContain("Revenue for Uganda fell by 83.3%.");
    await userEvent.type(search, " UGANDA");
    expect(shown()).toHaveLength(1);
    await userEvent.selectOptions(screen.getByLabelText("Status"), "Failed");
    expect(shown()).toEqual([]);
    expect(screen.getByText("No investigation matches.")).toBeVisible();
    await userEvent.clear(search);
    expect(shown()[0]).toContain("Orders?");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "In progress");
    expect(shown()).toHaveLength(1);
    expect(shown()[0]).toContain("Costs?");
  });

  it("says when there may be older ones", async () => {
    replies["GET runs"] = {
      runs: Array.from({ length: 100 }, (_, n) => ({ ...run, id: `r${n}` })),
    };
    show(<Investigations />);
    expect(await screen.findByText("The newest 100 are listed.")).toBeVisible();
  });

  it("says when the API has them switched off", async () => {
    replies["GET runs"] = {
      status: 404,
      body: { detail: "Not Found", code: "not_found" },
    };
    show(<Investigations />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This service doesn’t run investigations.",
    );
  });
});

describe("Investigation", () => {
  const plan = {
    current: {
      steps: [
        { id: "s1", tool: "ask_data", input: { question: "Revenue?" } },
        { id: "s2", tool: "compute", input: { op: "total", input: "s1" } },
      ],
    },
  };
  const step = { step_id: "s1", status: "running", error: null };

  function live(...states: object[]) {
    let poll = 0;
    replies["GET runs/ID/events"] = () => ({ events: [{}], next_after: ++poll });
    replies["GET runs/ID"] = () => ({
      ...run,
      ...states[Math.min(poll, states.length) - 1],
    });
    replies["GET runs/ID/plan"] = plan;
    replies["GET runs/ID/steps"] = { steps: [step] };
    replies["GET runs/ID/metrics"] = { metrics: [] };
    replies["GET runs/ID/report"] = reportOf("Words");
    replies["GET runs/ID/oversight"] = { clarification: null, approvals: [] };
  }

  const soon = () => new Date(Date.now() + 90 * 60_000).toISOString();
  const clarification = () => ({
    questions: [
      { about: "metric", text: "Worst by what?", options: ["Revenue", "Orders"] },
      { about: "period", text: "When?", options: ["2024", "2025"] },
    ],
    asked_at: "2026-01-02T10:00:00Z",
    expires_at: soon(),
    answers: null,
  });
  const approval = () => ({
    id: "ap1",
    kind: "plan",
    reason: "You asked to approve the plan.",
    plan_version: 1,
    assumptions: ["Completed orders only."],
    estimated_tokens: 3015,
    expires_at: soon(),
    decision: null,
    decided_at: null,
    comment: null,
  });

  it("puts the run's questions, and sends an option or other words", async () => {
    live({ status: "needs_input" });
    replies["GET runs/ID/plan"] = { current: null };
    replies["GET runs/ID/oversight"] = {
      clarification: clarification(),
      approvals: [],
    };
    replies["POST runs/ID/input"] = run;
    show(<Investigation id={RUN_ID} />);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Waiting for your answer",
    );
    const metricQuestion = screen.getByRole("group", { name: "Worst by what?" });
    await userEvent.click(within(metricQuestion).getByLabelText("Orders"));
    const go = screen.getByRole("button", { name: "Continue" });
    fireEvent.submit(go.closest("form")!); // the second one is still open
    const own = screen.getByLabelText("Your own answer: When?");
    await userEvent.type(own, "  ");
    fireEvent.submit(go.closest("form")!);
    expect(sent("POST")).toEqual([]);
    await userEvent.type(own, "Since May");
    const period = screen.getByRole("group", { name: "When?" });
    expect(within(period).getByLabelText("Something else")).toBeChecked();
    expect(screen.getByText(/^Cancelled in 1 h (29|30) min/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeVisible();
    await userEvent.click(go);
    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    expect(await sent("POST")[0]!.json()).toEqual({
      answers: ["Orders", "Since May"],
    });
  });

  it.each([
    ["Approve and run", "approve", "Looks right", "Looks right"],
    ["Reject and stop", "reject", " ", null],
  ])("shows the plan with its cost: %s", async (name, decision, typed, comment) => {
    live({ status: "awaiting_approval" });
    replies["GET runs/ID/steps"] = { steps: [] };
    replies["GET runs/ID/oversight"] = {
      clarification: null,
      approvals: [{ ...approval(), id: "old", decision: "approved" }, approval()],
    };
    replies["POST runs/ID/approvals/ap1"] = run;
    show(<Investigation id={RUN_ID} />);
    const panel = await screen.findByRole("region", { name: "Run this plan?" });
    expect(panel).toHaveTextContent("You asked to approve the plan.");
    expect(panel).toHaveTextContent("Completed orders only.");
    expect(panel).toHaveTextContent("about 3,015 model tokens");
    expect(screen.getByText("Revenue?")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    await userEvent.type(screen.getByLabelText(/^Comment/), typed);
    await userEvent.click(screen.getByRole("button", { name }));
    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    expect(await sent("POST")[0]!.json()).toEqual({ decision, comment });
  });

  it("says when a decision came too late", async () => {
    live({ status: "awaiting_approval" });
    const late = { ...approval(), assumptions: [], expires_at: "2026-01-01T00:00:00Z" };
    replies["GET runs/ID/oversight"] = { clarification: null, approvals: [late] };
    replies["POST runs/ID/approvals/ap1"] = {
      status: 409,
      body: { detail: "The run isn't waiting for this.", code: "run_not_waiting" },
    };
    show(<Investigation id={RUN_ID} />);
    expect(await screen.findByText(/^The time to reply is over/)).toBeVisible();
    expect(screen.queryByText("It assumes:")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Approve and run" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The run isn't waiting for this.",
    );
    expect(screen.getByRole("button", { name: "Approve and run" })).toBeEnabled();
  });

  it("keeps what was asked and said with a finished run", async () => {
    live({
      status: "cancelled",
      plan_approval: true,
      error: { code: "approval_rejected", message: "The plan was rejected." },
    });
    const decided_at = "2026-01-02T11:30:00Z";
    replies["GET runs/ID/oversight"] = {
      clarification: { ...clarification(), answers: ["Orders"] },
      approvals: [
        { ...approval(), decision: "approved", decided_at },
        {
          ...approval(),
          id: "ap2",
          plan_version: 2,
          decision: "rejected",
          comment: "Too broad",
        },
        { ...approval(), id: "ap3", plan_version: 3 },
      ],
    };
    show(<Investigation id={RUN_ID} />);
    const summary = await screen.findByText("Questions and approvals");
    const words = summary.closest("details")!.textContent;
    expect(words).toContain("Worst by what?OrdersWhen?Not answered");
    expect(words).toContain("Approved, 2 Jan 2026, 11:30 UTC");
    expect(words).toContain("Plan 2, about 3,015 tokensRejectedToo broad");
    expect(words).toContain("Plan 3, about 3,015 tokensNot decided");
    expect(
      screen.getByRole("link", { name: "Change it and try again" }),
    ).toHaveAttribute("href", expect.stringContaining("&approve=plan"));
  });

  it("follows a run to its report", async () => {
    live({ status: "executing" }, { status: "completed" });
    show(<Investigation id={RUN_ID} />);
    expect(await screen.findByRole("status")).toHaveTextContent("Running the steps");
    expect(screen.getByText("Revenue?").closest("li")).toHaveTextContent("(running)");
    expect(screen.getByText("Add up the results").closest("li")).toHaveTextContent(
      "(waiting)",
    );
    await waitFor(
      () => expect(screen.getByRole("status")).toHaveTextContent("Completed"),
      { timeout: 4000 },
    );
    expect(await screen.findByRole("region", { name: "Summary" })).toBeVisible();
    expect(screen.queryByText("How it was done")).toBeNull();
  });

  it("shows figures as they come, and that they aren't checked yet", async () => {
    live({ status: "executing" });
    replies["GET runs/ID/steps"] = {
      steps: [
        { ...step, status: "completed", output: { row_count: 18 } },
        { ...step, step_id: "s2", status: "completed", output: {} },
      ],
    };
    replies["GET runs/ID/metrics"] = { metrics: [metric] };
    show(<Investigation id={RUN_ID} />);
    expect(await screen.findByText("18 rows")).toBeVisible();
    expect(screen.getByText("Uganda -83.3%")).toBeVisible();
    expect(screen.getByText(/They are checked before the report/)).toBeVisible();
  });

  it("cancels a run", async () => {
    live({ status: "executing" }, { status: "executing", cancel_requested: true });
    replies["POST runs/ID/cancel"] = run;
    show(<Investigation id={RUN_ID} />);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(await screen.findByText(/Stopping after the current step/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  });

  it("says when cancelling didn't work, so it can be tried again", async () => {
    live({ status: "planning" });
    replies["GET runs/ID/plan"] = { current: null };
    replies["POST runs/ID/cancel"] = { status: 503, body: { detail: "Not now." } };
    show(<Investigation id={RUN_ID} />);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
    expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled();
  });

  it("explains a failed run and offers another go", async () => {
    live({
      status: "failed",
      error: { code: "step_failed", message: "A step failed." },
    });
    replies["GET runs/ID/steps"] = {
      steps: [
        { ...step, status: "failed", error: { code: "x", message: "No such column." } },
      ],
    };
    show(<Investigation id={RUN_ID} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A step failed.Error code: step_failed",
    );
    expect(screen.getByText("No such column.")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Change it and try again" }),
    ).toHaveAttribute(
      "href",
      "/investigations?objective=Which+country+fell+most%3F&as_of=2025-12-31",
    );
  });

  it("shows why a run can't be read", async () => {
    replies["GET runs/ID/events"] = {
      status: 404,
      body: { detail: "No such run.", code: "run_not_found" },
    };
    show(<Investigation id={RUN_ID} />);
    expect(screen.getByText("Loading the investigation…")).toBeVisible();
    expect(await screen.findByRole("alert")).toHaveTextContent("No such run.");
  });
});

describe("the report", () => {
  beforeEach(() => {
    replies["GET runs/ID/report"] = reportOf("Words");
    replies["GET runs/ID/metrics"] = { metrics: [metric] };
    replies["GET runs/ID/evidence/e1"] = evidence;
  });

  it("traces a figure to its value, query and rows, and closes again", async () => {
    show(<ReportView runId={RUN_ID} />);
    const [figure] = await screen.findAllByRole("button", { name: "-83.3%" });
    await userEvent.click(figure!);
    const trace = screen.getByRole("complementary");
    expect(await within(trace).findByText("-83.3333%")).toBeVisible();
    expect(
      within(trace).getByText("Divided by revenue in 2025-07, 5,190.00."),
    ).toBeVisible();
    expect(within(trace).getByText("December may be incomplete.")).toBeVisible();
    expect(await within(trace).findByText(/The first 12 of 18 rows/)).toHaveTextContent(
      "and stored. The query matched more",
    );
    expect(
      screen.getByRole("heading", { name: "Where this figure comes from" }),
    ).toHaveFocus();
    expect(figure).toHaveAttribute("aria-pressed", "true");

    await userEvent.keyboard("{Escape}");
    expect(figure).toHaveFocus();
    expect(screen.getByRole("complementary")).toHaveTextContent(
      "Select any underlined figure",
    );
    await userEvent.click(figure!);
    await userEvent.click(figure!);
    expect(figure).toHaveAttribute("aria-pressed", "false");
  });

  it("puts the figure's own rows first", async () => {
    replies["GET runs/ID/evidence/e1"] = {
      ...evidence,
      roles: { segment: "country" },
      rows: ["Kenya", "Tanzania", "Uganda"].flatMap((country) =>
        Array.from({ length: 6 }, (_, n) => ({ country, month: `2025-0${n + 7}` })),
      ),
    };
    show(<ReportView runId={RUN_ID} />);
    await userEvent.click(
      (await screen.findAllByRole("button", { name: "-83.3%" }))[0]!,
    );
    const trace = screen.getByRole("complementary");
    expect(
      await within(trace).findByText(/12 of 18 rows, Uganda's first/),
    ).toBeVisible();
    const cells = within(within(trace).getByRole("table")).getAllByRole("cell");
    expect(cells[0]).toHaveTextContent("Uganda");
  });

  it("says what can be selected, and nothing when nothing can", async () => {
    const words = reportOf("Words");
    const sourcesOnly = JSON.parse(
      JSON.stringify(words)
        .replaceAll('"kind":"metric"', '"kind":"text"')
        .replace(/"metric_id":"[^"]*"/g, '"metric_id":null'),
    );
    replies["GET runs/ID/report"] = sourcesOnly;
    const { unmount } = show(<ReportView runId={RUN_ID} />);
    const aside = await screen.findByRole("complementary");
    expect(aside).toHaveTextContent("Select a source to see its query and rows.");
    expect(aside).not.toHaveTextContent("underlined figure");
    unmount();

    replies["GET runs/ID/report"] = { ...words, sections: [] };
    show(<ReportView runId={RUN_ID} />);
    expect(await screen.findByRole("complementary")).not.toHaveTextContent("Select");
  });

  it("opens a source, and says when one can't be read", async () => {
    show(<ReportView runId={RUN_ID} />);
    const [source] = await screen.findAllByRole("button", { name: "E1" });
    replies["GET runs/ID/evidence/e1"] = {
      ...evidence,
      rows: [],
      row_count: 0,
      source: "database",
      truncated: false,
    };
    await userEvent.click(source!);
    expect(screen.getByRole("heading", { name: "Source E1" })).toBeVisible();
    expect(await screen.findByText(/0 rows, read/)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(source).toHaveFocus();
  });

  it("says when a trace can't be read", async () => {
    replies["GET runs/ID/metrics"] = { status: 500, body: { detail: "Broken." } };
    replies["GET runs/ID/evidence/e1"] = { status: 500, body: { detail: "Gone." } };
    show(<ReportView runId={RUN_ID} />);
    await userEvent.click(
      (await screen.findAllByRole("button", { name: "-83.3%" }))[0]!,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Broken.");
    await userEvent.click(screen.getAllByRole("button", { name: "E1" })[0]!);
    expect(await screen.findByRole("alert")).toHaveTextContent("Gone.");
  });

  it("has a short version and downloads of the one shown", async () => {
    show(<ReportView runId={RUN_ID} />);
    const link = screen.getByRole("link", { name: "Download HTML" });
    expect(link).toHaveAttribute(
      "href",
      `/api/v1/runs/${RUN_ID}/report?profile=analyst&format=html`,
    );
    await userEvent.click(screen.getByLabelText("Short version"));
    expect(link).toHaveAttribute(
      "href",
      `/api/v1/runs/${RUN_ID}/report?profile=executive&format=html`,
    );
    await waitFor(() => expect(requests.at(-1)!.url).toContain("profile=executive"));
  });

  it("leads with the chart, links to its parts and to the next question", async () => {
    const report = reportOf("Words");
    const [summary] = report.sections;
    const list = (title: string) => ({
      type: "list",
      title,
      items: [[{ kind: "text", text: "Why Uganda?", ref: null }]],
    });
    report.sections = [
      { ...summary!, blocks: summary!.blocks.slice(0, 1) },
      { key: "method", title: "Method", blocks: [list("Steps")] },
      { key: "recommendations", title: "Next", blocks: [list("Next questions")] },
      { key: "data", title: "Data", blocks: summary!.blocks.slice(3, 5) },
    ] as unknown as typeof report.sections;
    replies["GET runs/ID/report"] = report;
    const { container } = show(<ReportView runId={RUN_ID} />);
    const first = await screen.findByRole("region", { name: "Summary" });
    expect(first.querySelector("figure")).not.toBeNull();
    expect(container.querySelectorAll("figure")).toHaveLength(1);
    expect(screen.getAllByRole("link", { name: "Investigate this" })).toHaveLength(1);
    expect(screen.getByRole("link", { name: "Investigate this" })).toHaveAttribute(
      "href",
      "/investigations?objective=Why+Uganda%3F&as_of=2025-12-31",
    );
    const outline = screen.getByRole("navigation", { name: "In this report" });
    expect(
      within(outline)
        .getAllByRole("link")
        .map((l) => l.textContent),
    ).toEqual(["Summary", "Next", "Data", "Method"]);
    const fold = container.querySelector("details#method-fold")!;
    expect(fold).not.toHaveAttribute("open");
    await userEvent.click(within(outline).getByRole("link", { name: "Data" }));
    await userEvent.click(within(outline).getByRole("link", { name: "Method" }));
    expect(fold).toHaveAttribute("open");
  });

  it("traces a mark in a chart to the result it was read from", async () => {
    const report = reportOf("Words");
    const chart = report.sections[0]!.blocks.find((b) => b.type === "chart")!;
    (chart.spec.data as { values: object[] }).values = [
      {
        c: "Uganda",
        v: 3460,
        segment: "Uganda",
        period: "Sep 2025",
        label: "3,460",
        trace: { kind: "evidence", id: "e1" },
      },
    ];
    replies["GET runs/ID/report"] = report;
    const { container } = show(<ReportView runId={RUN_ID} />);
    expect(await screen.findByText(/or a point in a chart/)).toBeVisible();
    await waitFor(() =>
      expect(container.querySelector(".mark-rect path")).not.toBeNull(),
    );
    fireEvent.click(container.querySelector(".mark-rect path")!);
    const trace = screen.getByRole("complementary");
    expect(within(trace).getByText("Uganda, Sep 2025")).toBeVisible();
    expect(within(trace).getByText("3,460")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Source E1" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(container.querySelector(".pickable")).toHaveFocus();
  });

  it("says when it can't be read, and when no model wrote it", async () => {
    replies["GET runs/ID/report"] = { status: 500, body: { detail: "Broken." } };
    const { unmount } = show(<ReportView runId={RUN_ID} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Broken.");
    unmount();
    const report = reportOf("Words");
    report.metadata.narrative.source = "template";
    report.metadata.freshness = null;
    show(<ReportBody report={report} />);
    expect(screen.getByText(/without a language model/)).toBeVisible();
    expect(screen.queryByText(/Data read/)).toBeNull();
  });

  it.each(HOSTILE)("shows %s as text", async (words) => {
    const alert = vi.spyOn(window, "alert").mockImplementation(() => {});
    const { container } = show(<ReportBody report={reportOf(words)} />);
    await waitFor(() => expect(container.querySelector("svg.marks")).not.toBeNull());
    expect(
      container.querySelectorAll("script, img, [onerror], [onload], a"),
    ).toHaveLength(0);
    // All eleven places, chart aside.
    expect(screen.getAllByText(words, { exact: true }).length).toBeGreaterThanOrEqual(
      11,
    );
    expect(alert).not.toHaveBeenCalled();
  });
});

describe("Chart", () => {
  const spec = {
    data: { values: [{ c: "Kenya", v: 5 }] },
    mark: "bar",
    encoding: {
      y: { field: "c", type: "nominal" },
      x: { field: "v", type: "quantitative" },
      tooltip: [{ field: "c", title: "Country" }],
    },
  };

  it("shows a mark's values on hover", async () => {
    const { container } = render(<Chart spec={spec} />);
    await waitFor(() =>
      expect(container.querySelector(".mark-rect path")).not.toBeNull(),
    );
    const bar = container.querySelector(".mark-rect path")!;
    fireEvent.pointerOver(bar);
    fireEvent.pointerMove(bar);
    fireEvent.mouseOver(bar);
    fireEvent.mouseMove(bar);
    expect(await screen.findByText("Country:")).toBeVisible();
    fireEvent.mouseLeave(container.firstElementChild!);
    expect(screen.queryByText("Country:")).toBeNull();
  });

  it.each([
    [{ kind: "metric", id: "m1" }, [[{ kind: "metric", id: "m1" }]]],
    [{ kind: "other", id: "m1" }, []],
    [undefined, []],
  ])("passes on what a mark shows: %o", async (trace, calls) => {
    const onPick = vi.fn();
    const data = { values: [{ c: "Kenya", v: 5, trace }] };
    const { container } = render(<Chart spec={{ ...spec, data }} onPick={onPick} />);
    await waitFor(() =>
      expect(container.querySelector(".mark-rect path")).not.toBeNull(),
    );
    fireEvent.click(container.querySelector(".mark-rect path")!);
    expect(onPick.mock.calls).toEqual(calls);
  });

  it("loads nothing from elsewhere, and says when it can't draw", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const load = vi.fn();
    vi.stubGlobal("fetch", load);
    render(<Chart spec={{ mark: "nonsense", encoding: 3 }} />);
    expect(await screen.findByText(/This chart can’t be drawn here/)).toBeVisible();
    const { container } = render(
      <Chart spec={{ ...spec, data: { url: "https://elsewhere.test/d.json" } }} />,
    );
    await waitFor(() => expect(container.querySelector("svg, p")).not.toBeNull());
    expect(load).not.toHaveBeenCalled();
  });
});

describe("the rest", () => {
  it("marks the current page in the navigation", () => {
    nav.path = "/investigations/1";
    render(<Nav />);
    expect(screen.getByRole("link", { current: "page" })).toHaveTextContent(
      "Investigate",
    );
  });

  it("retries only a lost connection", () => {
    render(<Providers>here</Providers>);
    const retry = newQueryClient().getDefaultOptions().queries!.retry as (
      n: number,
      e: Error,
    ) => boolean;
    expect(retry(0, new ApiError("", 0))).toBe(true);
    expect(retry(2, new ApiError("", 0))).toBe(false);
    expect(retry(0, new ApiError("", 500))).toBe(false);
    expect(retry(0, new Error())).toBe(false);
  });
});
