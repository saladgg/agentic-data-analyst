import type { ReactNode } from "react";

interface Props {
  caption: ReactNode;
  columns: { name: string; numeric: boolean }[];
  rows: ReactNode[][];
  hideCaption?: boolean;
  /** Scrolls by itself, its headings in place, when it is long. */
  bounded?: boolean;
}

export function DataTable({ caption, columns, rows, hideCaption, bounded }: Props) {
  return (
    // Focusable, so a wide table can be scrolled with the keyboard.
    <div
      className={`overflow-auto ${bounded ? "max-h-80" : ""}`}
      role="region"
      aria-label="Table"
      tabIndex={0}
    >
      <table className="border-collapse text-sm">
        <caption
          className={hideCaption ? "sr-only" : "pb-2 text-left text-base font-semibold"}
        >
          {caption}
        </caption>
        <thead>
          <tr className="border-b border-edge text-muted">
            {columns.map((c, i) => (
              <th
                key={i}
                scope="col"
                className={`py-2 pr-8 font-medium ${bounded ? "sticky top-0 bg-page" : ""} ${c.numeric ? "text-right" : "text-left"}`}
              >
                {c.name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r} className="border-b border-line">
              {row.map((cell, i) => (
                <td
                  key={i}
                  className={`py-2 pr-8 ${columns[i]?.numeric ? "text-right tabular-nums" : "text-left"}`}
                >
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length === 0 && <p className="py-3 text-muted">No rows.</p>}
    </div>
  );
}
