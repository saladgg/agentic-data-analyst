import { cellText, columnName, isPeriod, type Row } from "@/lib/table";

/** Vega-Lite specs: the API's, in this app's theme, and one for answers. */

export type Spec = Record<string, unknown>;

/**
 * The API's palette (agent/report/charts.py) and the same hues for a dark
 * surface. Both orders are checked for colour-blind separation.
 */
const DARK: Record<string, string> = {
  "#257de0": "#3d8bea",
  "#f47230": "#e8632a",
  "#00b894": "#00a885",
  "#f2a600": "#c48a00",
  "#ee7fac": "#d9659a",
  "#008a17": "#2f9a3f",
  "#6a4ce2": "#7f68ee",
  "#ec4647": "#e04a4b",
  // Not series: what the findings don't name, and the labels' ink.
  "#8a90a2": "#6c7285",
  "#191919": "#ecedf3",
};
const INK = {
  light: { text: "#1b1d29", muted: "#5b6072", grid: "#e3e6ec", surface: "#ffffff" },
  dark: { text: "#ecedf3", muted: "#a3a8ba", grid: "#343746", surface: "#17181f" },
};

function recolour(value: unknown, surface: string): unknown {
  if (typeof value === "string") {
    const key = value.toLowerCase();
    return key === "#ffffff" ? surface : (DARK[key] ?? value);
  }
  if (Array.isArray(value)) return value.map((v) => recolour(v, surface));
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value).map(([k, v]) => [k, recolour(v, surface)]),
    );
  }
  return value;
}

/** The spec in the page's fonts and colours. Its data isn't touched. */
export function themed(spec: Spec, dark: boolean): Spec {
  const ink = dark ? INK.dark : INK.light;
  const { data, title, ...drawing } = spec;
  const drawn = (dark ? recolour(drawing, ink.surface) : drawing) as Spec;
  return {
    ...drawn,
    data,
    // The page shows the title as a heading.
    ...(title === undefined ? {} : { title: null }),
    config: {
      background: "transparent",
      font: "Schibsted Grotesk Variable, sans-serif",
      view: { stroke: null },
      axis: {
        gridColor: ink.grid,
        domainColor: ink.grid,
        tickColor: ink.grid,
        labelColor: ink.muted,
        titleColor: ink.muted,
        titleFontWeight: "normal",
        labelFontSize: 12,
        titleFontSize: 12,
        labelLimit: 160,
      },
      text: { color: ink.text, fontSize: 12 },
      legend: {
        labelColor: ink.text,
        titleColor: ink.muted,
        titleFontWeight: "normal",
        labelFontSize: 12,
      },
    },
  };
}

/**
 * An answer's rows in the order to show them, in the chart and the table:
 * as the query ordered them when it did (by time, or by size), otherwise
 * largest first.
 */
export function inOrder(rows: Row[], label: string, measure: string): Row[] {
  const labels = rows.map((row) => String(row[label]));
  if (labels.every(isPeriod)) {
    return rows.toSorted((a, b) => (String(a[label]) < String(b[label]) ? -1 : 1));
  }
  const sizes = rows.map((row) => Number(row[measure]));
  const steps = sizes.slice(1).map((size, i) => size - sizes[i]!);
  const ordered = steps.every((s) => s <= 0) || steps.every((s) => s >= 0);
  return ordered
    ? rows
    : rows.toSorted((a, b) => Number(b[measure]) - Number(a[measure]));
}

/** Rows over time as a line, others as bars; ``rows`` are ``inOrder``. */
export function answerChart(rows: Row[], label: string, measure: string): Spec {
  const values = rows.map((row) => ({
    label: String(row[label] ?? "—"),
    value: row[measure] === null ? null : Number(row[measure]),
    shown: cellText(row[measure], measure),
  }));
  const line = isLine(rows, label);
  const category = {
    field: "label",
    type: "nominal",
    sort: null,
    title: null,
    axis: line ? { labelAngle: 0, labelOverlap: true } : {},
  };
  const amount = {
    field: "value",
    type: "quantitative",
    title: columnName(measure),
    axis: { tickCount: 5, domain: false, ticks: false },
  };
  const tooltip = [
    { field: "label", type: "nominal", title: columnName(label) },
    { field: "shown", type: "nominal", title: columnName(measure) },
  ];
  const what = `${columnName(measure)} by ${columnName(label).toLowerCase()}`;
  const common = {
    $schema: "https://vega.github.io/schema/vega-lite/v6.json",
    description: `${line ? "Line" : "Bar"} chart: ${what}. The table has the values.`,
    width: "container",
    autosize: { type: "fit-x", contains: "padding" },
    data: { values },
  };
  if (!line) {
    return {
      ...common,
      height: { step: 30 },
      mark: {
        type: "bar",
        color: "#257de0",
        cornerRadiusEnd: 4,
        height: { band: 0.65 },
      },
      encoding: { y: category, x: amount, tooltip },
    };
  }
  return {
    ...common,
    height: 260,
    encoding: { x: category, y: amount },
    layer: [
      {
        mark: {
          type: "line",
          color: "#257de0",
          strokeWidth: 2,
          point: { size: 64, filled: true, color: "#257de0" },
        },
      },
      // A wider, unseen target: a point is too small to hit.
      { mark: { type: "point", size: 600, opacity: 0 }, encoding: { tooltip } },
    ],
  };
}

/** Enough periods to show a course rather than a comparison. */
export const isLine = (rows: Row[], label: string) =>
  rows.length > 2 && rows.every((row) => isPeriod(String(row[label])));
