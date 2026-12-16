/** Result rows as the API sends them, made readable. */

export type Row = Record<string, unknown>;

const NUMBER = /^-?\d+(\.\d+)?$/;
export const isId = (column: string) => /(^|_)id$/i.test(column);
// Names, not amounts: no thousands separators.
const isName = (column: string) =>
  isId(column) || /(^|_)(year|month|day)$/i.test(column);

/** 2025, 2025-07, 2025-Q3 or a date. */
export const isPeriod = (text: string) => /^\d{4}(-|$)/.test(text);

/** order_items -> Order items */
export function columnName(column: string): string {
  const words = column.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Exact decimals arrive as strings. */
export function isNumber(value: unknown): boolean {
  return typeof value === "number" || (typeof value === "string" && NUMBER.test(value));
}

export function columnsOf(rows: Row[]): { name: string; numeric: boolean }[] {
  return Object.keys(rows[0] ?? {}).map((name) => {
    const values = rows.map((r) => r[name]).filter((v) => v !== null);
    return { name, numeric: values.length > 0 && values.every(isNumber) };
  });
}

/** Groups the digits of a number without rounding or re-parsing it. */
export function cellText(value: unknown, column: string): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "object") return JSON.stringify(value);
  const text = String(value);
  if (!isNumber(value) || isName(column) || text.includes("e")) return text;
  const [whole = "", fraction] = text.split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+$)/g, ",");
  return fraction === undefined ? grouped : `${grouped}.${fraction}`;
}

/** The label and measure to draw, or null when a chart wouldn't help. */
export function chartColumns(rows: Row[]): { label: string; measure: string } | null {
  if (rows.length < 2 || rows.length > 50) return null;
  const columns = columnsOf(rows).filter((c) => !isId(c.name));
  const measure = columns.find((c) => c.numeric && !isName(c.name));
  const label = columns.find((c) => c !== measure && (!c.numeric || isName(c.name)));
  if (!measure || !label) return null;
  // One bar per label; more than one row each is another chart.
  const labels = new Set(rows.map((r) => String(r[label.name])));
  return labels.size === rows.length
    ? { label: label.name, measure: measure.name }
    : null;
}
