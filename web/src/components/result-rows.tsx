import { DataTable } from "@/components/data-table";
import { cellText, columnName, columnsOf, type Row } from "@/lib/table";

export function ResultRows({
  rows,
  caption,
  bounded,
}: {
  rows: Row[];
  caption: string;
  bounded?: boolean;
}) {
  const columns = columnsOf(rows);
  return (
    <DataTable
      caption={caption}
      hideCaption
      bounded={bounded}
      columns={columns.map((c) => ({ ...c, name: columnName(c.name) }))}
      rows={rows.map((row) =>
        columns.map((c) => <Cell key={c.name} text={cellText(row[c.name], c.name)} />),
      )}
    />
  );
}

export function Sql({ code }: { code: string }) {
  return (
    <pre
      className="overflow-x-auto rounded-md bg-mist p-4 font-mono text-sm whitespace-pre-wrap"
      tabIndex={0}
    >
      <code>{code}</code>
    </pre>
  );
}

/** Dates and names stay on one line; long text wraps instead of pushing the rest away. */
export function Cell({ text }: { text: string }) {
  return text.length <= 40 ? (
    <span className="whitespace-nowrap">{text}</span>
  ) : (
    <span className="block w-80 max-w-[60vw] wrap-anywhere">{text}</span>
  );
}
