import type { Metric } from "@/lib/api";
import { cellText } from "@/lib/table";

const NAMES: Record<string, string> = {
  total: "Total",
  share: "Share of",
  value: "",
  abs_change: "Change in",
  pct_change: "Percentage change in",
  count: "Number of values of",
  min: "Lowest",
  max: "Highest",
  mean: "Mean",
  median: "Median",
};
const UNDEFINED: Record<string, string> = {
  zero_denominator: "it would divide by zero",
  negative_denominator: "it would divide by a negative number",
  missing_value: "a value is missing",
  no_values: "there are no values",
};

/** A metric in words: what it is, its unrounded value, and how it was made. */
export function derivation(metric: Metric): {
  what: string;
  exact: string;
  how: string | null;
} {
  const measure = metric.measure.replaceAll("_", " ");
  const name = `${NAMES[metric.name] ?? metric.name} ${measure}`.trim();
  const when =
    metric.comparison_period && metric.period
      ? `from ${metric.comparison_period} to ${metric.period}`
      : metric.period && `in ${metric.period.replace("/", " to ")}`;
  const what = [name, metric.segment && `for ${metric.segment}`, when]
    .filter(Boolean)
    .join(" ");

  let exact = "Not defined";
  if (metric.value !== null) {
    exact = cellText(metric.value, "value") + (metric.unit === "percent" ? "%" : "");
  }
  const how: string[] = [];
  if (metric.undefined) {
    how.push(
      `It has no value because ${UNDEFINED[metric.undefined] ?? metric.undefined}.`,
    );
  }
  if (metric.denominator) {
    const { label, value } = metric.denominator;
    how.push(`Divided by ${label}, ${cellText(value, "value")}.`);
  }
  if (metric.op === "rank")
    how.push("Picked by ranking the figures of an earlier step.");
  return {
    what: what.charAt(0).toUpperCase() + what.slice(1),
    exact,
    how: how.length > 0 ? how.join(" ") : null,
  };
}
