"use client";

import { useQuery } from "@tanstack/react-query";
import {
  createContext,
  type ReactNode,
  use,
  useCallback,
  useEffect,
  useRef,
} from "react";
import type { Source } from "@/components/chart";
import { ErrorNote } from "@/components/error-note";
import { ResultRows, Sql } from "@/components/result-rows";
import { api, type Metric, type Report } from "@/lib/api";
import { timeText } from "@/lib/dates";
import { derivation } from "@/lib/derivation";
import { canTrace, segmentFirst, selectable } from "@/lib/report";
import { cellText } from "@/lib/table";

/**
 * Any figure in a report can be followed back: what it is exactly, how code
 * computed it, and the query and rows it came from.
 */

export type Target = Source;

export const TraceContext = createContext<{
  target: Target | null;
  open: (target: Target | null) => void;
}>({ target: null, open: () => {} });

const PANEL = "trace";
const UNDERLINED =
  "font-semibold text-plum underline decoration-dotted decoration-2 underline-offset-4";
const ROWS = 12;

/** A figure or a source in the report. ``quiet``: in a table of them. */
export function Traced({
  kind,
  id,
  quiet,
  children,
}: Target & { quiet?: boolean; children: ReactNode }) {
  const { target, open } = use(TraceContext);
  const pressed = target?.kind === kind && target.id === id;
  return (
    <button
      type="button"
      className={
        quiet ? "traced font-normal! text-ink! aria-pressed:text-on-plum!" : "traced"
      }
      aria-pressed={pressed}
      aria-controls={PANEL}
      onClick={() => open(pressed ? null : { kind, id })}
    >
      {children}
    </button>
  );
}

/** ``children`` has the place while no figure is selected. */
export function Trace({
  runId,
  report,
  children,
}: {
  runId: string;
  report: Report;
  children: ReactNode;
}) {
  const { target, open } = use(TraceContext);
  const heading = useRef<HTMLHeadingElement>(null);
  const opener = useRef<HTMLElement>(null);
  const panel = useRef<HTMLElement>(null);
  const metrics = useQuery({
    queryKey: ["metrics", runId],
    queryFn: () => api.metrics(runId),
    enabled: target?.kind === "metric",
    staleTime: Infinity,
  });

  useEffect(() => {
    if (target === null) return;
    // Keyboard and screen reader users go along, and back on closing.
    opener.current = document.activeElement as HTMLElement | null;
    heading.current?.focus({ preventScroll: true });
    const sheet = panel.current;
    if (!sheet) return;
    sheet.scrollTop = 0;
    // On a small screen the panel is a sheet over the lower two thirds:
    // keep the figure it is about in sight above it.
    const bottom = opener.current?.getBoundingClientRect().bottom ?? 0;
    const room = window.innerHeight * 0.3;
    if (getComputedStyle(sheet).position === "fixed" && bottom > room) {
      window.scrollBy({ top: bottom - room });
    }
  }, [target]);

  const close = useCallback(() => {
    open(null);
    opener.current?.focus();
  }, [open]);

  useEffect(() => {
    if (target === null) return;
    // Wherever the focus is by now.
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && close();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [target, close]);

  const metric = metrics.data?.find((m) => m.id === target?.id);
  const evidence =
    target?.kind === "evidence" ? [target.id] : (metric?.evidence_ids ?? []);
  const label = (id: string) =>
    report.metadata.evidence.find((e) => e.id === id)?.label ?? "Source";

  if (target === null) {
    const { figures, sources } = selectable(report);
    return (
      <aside
        id={PANEL}
        aria-label="About this report"
        className="hidden border-l border-line pl-6 lg:block"
      >
        <div className="sticky top-6 space-y-6">
          {figures ? (
            <p className="text-muted">
              Select any <span className={UNDERLINED}>underlined figure</span>{" "}
              {canTrace(report) && "or a point in a chart "}to see where it comes from.
            </p>
          ) : (
            sources && (
              <p className="text-muted">
                Select a <span className={UNDERLINED}>source</span> to see its query and
                rows.
              </p>
            )
          )}
          {children}
        </div>
      </aside>
    );
  }
  return (
    <aside
      id={PANEL}
      aria-labelledby="trace-title"
      ref={panel}
      className="fixed inset-x-0 bottom-0 z-10 max-h-[65dvh] overflow-y-auto border-t-4 border-plum bg-page p-5 shadow-2xl lg:sticky lg:top-6 lg:max-h-[calc(100dvh-3rem)] lg:self-start lg:border-t-0 lg:border-l-4 lg:py-1 lg:pl-6 lg:shadow-none"
    >
      <div className="flex items-start justify-between gap-4">
        <h2
          ref={heading}
          id="trace-title"
          tabIndex={-1}
          className="text-lg font-semibold outline-none"
        >
          {target.kind === "metric"
            ? "Where this figure comes from"
            : `Source ${label(target.id)}`}
        </h2>
        <button type="button" className="link min-h-6 shrink-0" onClick={close}>
          Close
        </button>
      </div>
      {metrics.isError && target.kind === "metric" && (
        <ErrorNote error={metrics.error} />
      )}
      {metric && <MetricTrace metric={metric} />}
      {target.value && (
        <div className="space-y-3 pt-3">
          <p>{target.value.what}</p>
          <p className="text-3xl font-semibold break-all">{target.value.text}</p>
        </div>
      )}
      {evidence.map((id) => (
        <EvidenceTrace
          key={id}
          runId={runId}
          id={id}
          label={label(id)}
          segment={target.kind === "metric" ? metric?.segment : null}
        />
      ))}
    </aside>
  );
}

function MetricTrace({ metric }: { metric: Metric }) {
  const { what, exact, how } = derivation(metric);
  return (
    <div className="space-y-3 pt-3">
      <p>{what}</p>
      <p className="text-3xl font-semibold break-all">{exact}</p>
      {how && <p className="text-muted">{how}</p>}
      {metric.caveats.map((c) => (
        <p key={c.message} className="border-l-2 border-edge pl-3 text-sm">
          {c.message}
        </p>
      ))}
    </div>
  );
}

/** ``segment``: the figure's, whose rows come first. */
function EvidenceTrace({
  runId,
  id,
  label,
  segment,
}: {
  runId: string;
  id: string;
  label: string;
  segment?: string | null;
}) {
  const evidence = useQuery({
    queryKey: ["evidence", runId, id],
    queryFn: () => api.evidence(runId, id),
    staleTime: Infinity,
  });
  if (evidence.isError) return <ErrorNote error={evidence.error} />;
  if (!evidence.data) return <p className="pt-4 text-muted">Loading the source…</p>;
  const {
    question,
    sql,
    rows,
    row_count,
    assumptions,
    executed_at,
    source,
    truncated,
    roles,
  } = evidence.data;
  const { rows: ordered, matched } = segmentFirst(rows, roles?.segment, segment);
  const shown = Math.min(ROWS, rows.length);
  return (
    <div className="mt-5 space-y-3 border-t border-line pt-4">
      <h3 className="font-semibold">
        {label}: {question}
      </h3>
      {assumptions.map((a) => (
        <p key={a} className="text-sm">
          Assumed: {a}
        </p>
      ))}
      <ResultRows rows={ordered.slice(0, ROWS)} caption={`Rows of ${label}`} />
      <p className="text-sm text-muted">
        {matched > 0
          ? `${shown} of ${cellText(row_count, "rows")} rows, ${segment}'s first`
          : row_count > ROWS
            ? `The first ${ROWS} of ${cellText(row_count, "rows")} rows`
            : `${row_count} rows`}
        , read {timeText(executed_at)}
        {source === "cache" && " and stored"}.
        {truncated && " The query matched more than it may return."}
      </p>
      <details>
        <summary className="py-1 font-medium">The query</summary>
        <Sql code={sql} />
      </details>
    </div>
  );
}
