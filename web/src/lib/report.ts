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

/** What a reader can select in it: figures (and chart points), sources. */
export function selectable({ sections }: Report): {
  figures: boolean;
  sources: boolean;
} {
  const found = { figures: false, sources: false };
  const walk = (value: unknown): void => {
    if (Array.isArray(value)) return value.forEach(walk);
    if (value === null || typeof value !== "object") return;
    const node = value as Record<string, unknown>;
    // A span refers by ``ref``, a chart point's trace by ``id``.
    const ref = node.ref ?? node.id;
    if (node.kind === "metric" && ref) found.figures = true;
    if (node.kind === "evidence" && ref) found.sources = true;
    if (node.metric_id) found.figures = true;
    Object.values(node).forEach(walk);
  };
  walk(sections);
  return found;
}

/**
 * A figure's rows first: those of its segment, in their order, then the
 * rest. ``segment`` names the empty value as the server does.
 */
export function segmentFirst(
  rows: Record<string, unknown>[],
  column: string | undefined,
  segment: string | null | undefined,
): { rows: Record<string, unknown>[]; matched: number } {
  if (!column || segment == null) return { rows, matched: 0 };
  const name = (v: unknown) => (v === null || v === undefined ? NO_SEGMENT : String(v));
  const mine = rows.filter((row) => name(row[column]) === segment);
  if (mine.length === 0) return { rows, matched: 0 };
  return {
    rows: [...mine, ...rows.filter((row) => name(row[column]) !== segment)],
    matched: mine.length,
  };
}

/** What the server calls a segment whose value is empty (compute.py). */
const NO_SEGMENT = "(none)";
