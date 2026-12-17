import {
  api,
  type Metric,
  type Oversight,
  type Plan,
  type PlanStep,
  type Run,
  type RunStatus,
  type Step,
} from "@/lib/api";

export const STATUS: Record<RunStatus, string> = {
  queued: "Waiting to start",
  planning: "Planning the analysis",
  needs_input: "Waiting for your answer",
  awaiting_approval: "Waiting for your approval",
  executing: "Running the steps",
  replanning: "A step failed; planning another way",
  analysing: "Checking the numbers",
  reporting: "Writing the report",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
};

export const finished = (status: RunStatus) =>
  status === "completed" || status === "failed" || status === "cancelled";

/** What each computation (agent/tools/compute.py) does. */
const COMPUTES: Record<string, string> = {
  total: "Add up the results",
  share: "Work out each share of the total",
  period_change: "Work out the change",
  series_change: "Work out the change from each period to the next",
  rank: "Rank the results",
  summary_stats: "Summarise the results",
};
const RANKED_BY: Record<string, string> = {
  value: "value",
  abs_change: "change",
  pct_change: "percentage change",
};

/** What a plan step does, in a few words. */
export function describeStep(step: PlanStep): string {
  const input = step.input as Record<string, string | undefined>;
  if (step.tool === "ask_data") return input.question ?? "";
  if (step.tool !== "compute") return "Read which data may be used";
  const op = input.op ?? "";
  const words = [COMPUTES[op] ?? `Compute ${op.replaceAll("_", " ")}`];
  if (input.from_period) {
    words.push("from", input.from_period, "to", input.to_period ?? "the end");
  }
  if (input.by) words.push("by", RANKED_BY[input.by] ?? input.by);
  return words.join(" ");
}

export type StepState = "waiting" | Step["status"];

export interface StepProgress {
  id: string;
  text: string;
  state: StepState;
  error: string | null;
  /** What it produced, in short. */
  result: string | null;
}

const SHOWN = 4;

/** The rows a question returned, or the figures a computation made. */
function resultOf(step: Step | undefined, metrics: Metric[]): string | null {
  if (step?.status !== "completed") return null;
  const rows = step.output?.row_count;
  if (typeof rows === "number") return rows === 1 ? "1 row" : `${rows} rows`;
  const made = metrics.filter((m) => m.step_id === step.step_id && m.value !== null);
  // Of a change, the change; its start and end come with it.
  const name = ["pct_change", "abs_change"].find((n) => made.some((m) => m.name === n));
  const figures = made.filter((m) => !name || m.name === name);
  if (figures.length === 0) return null;
  const words = figures
    .slice(0, SHOWN)
    .map((m) => [m.segment, figureText(m)].filter(Boolean).join(" "));
  const rest = figures.length - SHOWN;
  return words.join(", ") + (rest > 0 ? ` and ${rest} more` : "");
}

/** Rounded as in the report; the exact value is a click away there. */
function figureText({ value, unit }: Metric): string {
  const percent = unit === "percent";
  const text = Number(value).toLocaleString("en-US", {
    maximumFractionDigits: percent ? 1 : 2,
  });
  return percent ? `${text}%` : text;
}

/** The current plan's steps with what has become of each. */
export function progress(
  plan: Plan | null,
  steps: Step[],
  metrics: Metric[] = [],
): StepProgress[] {
  const ran = new Map(steps.map((s) => [s.step_id, s]));
  return (plan?.steps ?? []).map((step) => {
    const done = ran.get(step.id);
    return {
      id: step.id,
      text: describeStep(step),
      state: done?.status ?? "waiting",
      error: done?.error?.message ?? null,
      result: resultOf(done, metrics),
    };
  });
}

export interface LiveRun {
  after: number;
  run: Run;
  plan: Plan | null;
  steps: Step[];
  metrics: Metric[];
  oversight: Oversight;
}

/**
 * The run's state, read again only when it has new events: one small
 * request per poll while nothing happens.
 */
export async function follow(id: string, seen?: LiveRun): Promise<LiveRun> {
  const { events, next_after } = await api.events(id, seen?.after ?? 0);
  if (seen && events.length === 0) return seen;
  const [run, plan, steps, metrics, oversight] = await Promise.all([
    api.run(id),
    api.plan(id),
    api.steps(id),
    api.metrics(id),
    api.oversight(id),
  ]);
  return { after: next_after, run, plan, steps, metrics, oversight };
}
