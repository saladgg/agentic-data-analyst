import type { ChartBlock, Report, Section, Span } from "@/lib/api";

/** How a report is laid out here. What it says is the API's. */

const ORDER: Section["key"][] = [
  "summary",
  "findings",
  "interpretation",
  "recommendations",
  "data",
  "limitations",
];
const FOLDED: Section["key"][] = ["scope", "method", "evidence"];

/** The answer and what follows from it, then (folded) how it was reached. */
export function arrange(sections: Report["sections"]): {
  open: Section[];
  folded: Section[];
} {
  const pick = (keys: Section["key"][]) =>
    keys.flatMap((key) => sections.filter((s) => s.key === key));
  return { open: pick(ORDER), folded: pick(FOLDED) };
}

/**
 * The chart to put under the summary: the first that draws a figure of the
 * first finding, or else the first.
 */
export function leadChart(sections: Report["sections"]): ChartBlock | undefined {
  const blocks = sections.flatMap((s) => s.blocks);
  const charts = blocks.filter((b) => b.type === "chart");
  const finding = blocks.find((b) => b.type === "finding");
  const shown = new Set(finding?.statement.map((span: Span) => span.ref));
  return charts.find((chart) => traced(chart).some((id) => shown.has(id))) ?? charts[0];
}

/** Whether its charts say what their marks show; older ones don't. */
export const canTrace = ({ sections }: Report) =>
  sections.some((s) =>
    s.blocks.some((b) => b.type === "chart" && traced(b).length > 0),
  );

function traced({ spec }: ChartBlock): (string | undefined)[] {
  const { values } = (spec.data ?? {}) as { values?: { trace?: { id?: string } }[] };
  return (values ?? []).flatMap((v) => v.trace?.id ?? []);
}
