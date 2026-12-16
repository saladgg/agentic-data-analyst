"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { createContext, use, useMemo, useState } from "react";
import { Chart } from "@/components/chart";
import { DataTable } from "@/components/data-table";
import { ErrorNote } from "@/components/error-note";
import { Cell, Sql } from "@/components/result-rows";
import { Trace, TraceContext, type Target, Traced } from "@/components/trace";
import {
  api,
  type Block,
  type ChartBlock,
  type Profile,
  type Report,
  type Section,
  type Span,
  type TableBlock,
} from "@/lib/api";
import { dayText, timeText } from "@/lib/dates";
import { arrange, leadChart } from "@/lib/report";

const PROFILES: { value: Profile; name: string }[] = [
  { value: "analyst", name: "Full report" },
  { value: "executive", name: "Short version" },
];

export function ReportView({ runId }: { runId: string }) {
  // In the address, so a reload or a shared link shows the same version.
  const short = useSearchParams().get("version") === "short";
  const [profile, setProfile] = useState<Profile>(short ? "executive" : "analyst");
  const [target, setTarget] = useState<Target | null>(null);
  const trace = useMemo(() => ({ target, open: setTarget }), [target]);
  const report = useQuery({
    queryKey: ["report", runId, profile],
    queryFn: () => api.report(runId, profile),
    staleTime: Infinity, // Stored reports never change.
  });

  return (
    <TraceContext value={trace}>
      <div className="flex flex-wrap items-center gap-x-8 gap-y-3">
        <fieldset className="flex divide-x divide-edge overflow-hidden rounded-md border border-edge">
          <legend className="sr-only">Version</legend>
          {PROFILES.map(({ value, name }) => (
            <label key={value} className="segment">
              <input
                type="radio"
                name="profile"
                className="absolute inset-0 cursor-pointer opacity-0"
                checked={profile === value}
                onChange={() => {
                  setProfile(value);
                  const query = value === "executive" ? "?version=short" : "";
                  window.history.replaceState(
                    null,
                    "",
                    window.location.pathname + query,
                  );
                }}
              />
              {name}
            </label>
          ))}
        </fieldset>
        {/* Plain links: the browser's own download. */}
        <p className="flex gap-5">
          <a
            className="link"
            href={api.downloadUrl(runId, profile, "markdown")}
            download
          >
            Download Markdown
          </a>
          <a className="link" href={api.downloadUrl(runId, profile, "html")} download>
            Download HTML
          </a>
        </p>
      </div>
      {report.isPending && <p className="text-muted">Loading the report…</p>}
      {report.isError && <ErrorNote error={report.error} />}
      {report.data && (
        <div
          className={`${target ? "max-lg:pb-[65dvh]" : ""} gap-12 lg:grid lg:grid-cols-[minmax(0,1fr)_22rem]`}
        >
          <ReportBody report={report.data} />
          <Trace runId={runId} report={report.data}>
            <Outline report={report.data} />
          </Trace>
        </div>
      )}
    </TraceContext>
  );
}

const AsOf = createContext("");

/**
 * The answer and its chart first, then what follows from it, then the
 * numbers. How it was worked out is there, folded.
 */
export function ReportBody({ report }: { report: Report }) {
  const { metadata, sections } = report;
  const { narrative, freshness, models } = metadata;
  const lead = leadChart(sections);
  const { open, folded } = arrange(sections);
  return (
    <AsOf value={metadata.as_of}>
      <div className="min-w-0 space-y-12">
        {open.map((section) => (
          <section
            key={section.key}
            aria-labelledby={section.key}
            className={`space-y-5 ${section.key === "summary" ? SUMMARY : ""}`}
          >
            <SectionTitle section={section} />
            {section.blocks
              .filter((block) => block !== lead)
              .map((block, i) => (
                <BlockView key={i} block={block} />
              ))}
            {section.key === "summary" && lead && <ChartView block={lead} />}
          </section>
        ))}
        {folded.length > 0 && (
          <div className="border-b border-line">
            {folded.map((section) => (
              <section
                key={section.key}
                aria-labelledby={section.key}
                className="border-t border-line"
              >
                <details id={`${section.key}-fold`}>
                  <summary className="py-3">
                    <SectionTitle section={section} folded />
                  </summary>
                  <div className="space-y-5 pt-2 pb-8">
                    {section.blocks.map((block, i) => (
                      <BlockView key={i} block={block} />
                    ))}
                  </div>
                </details>
              </section>
            ))}
          </div>
        )}
        <footer className="space-y-1 border-t border-line pt-4 text-sm text-muted">
          <p>
            {narrative.source === "model"
              ? `Text written by ${models.narrate}; every number inserted by code.`
              : "Text and numbers written by code, without a language model."}
          </p>
          {freshness && <p>Data read {timeText(freshness.newest)}.</p>}
          <p>
            Report made {timeText(metadata.generated_at)}, counting back from{" "}
            {dayText(metadata.as_of)}.
          </p>
        </footer>
      </div>
    </AsOf>
  );
}

function SectionTitle({ section, folded }: { section: Section; folded?: boolean }) {
  return (
    <h2
      id={section.key}
      className={`scroll-mt-6 font-semibold ${folded ? "inline text-lg" : "text-xl"}`}
    >
      {section.title}
    </h2>
  );
}

function Outline({ report }: { report: Report }) {
  const { open, folded } = arrange(report.sections);
  return (
    <nav aria-label="In this report">
      <p aria-hidden className="pb-1 font-semibold">
        In this report
      </p>
      <ul>
        {[...open, ...folded].map(({ key, title }) => (
          <li key={key}>
            <a
              href={`#${key}`}
              className="block py-1 text-muted hover:text-ink hover:underline hover:underline-offset-4"
              onClick={() => {
                const fold = document.getElementById(`${key}-fold`);
                if (fold instanceof HTMLDetailsElement) fold.open = true;
              }}
            >
              {title}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

// The answer is read first, so it is set larger than the rest.
const SUMMARY = "[&>p]:max-w-[44ch] [&>p]:text-2xl [&>p]:leading-snug";
const READ = "max-w-[68ch] font-read text-[1.0625rem] leading-relaxed";

function Prose({ spans }: { spans: Span[] }) {
  return spans.map((span, i) =>
    (span.kind === "metric" || span.kind === "evidence") && span.ref ? (
      <Traced key={i} kind={span.kind} id={span.ref}>
        {span.text}
      </Traced>
    ) : (
      <span key={i}>{span.text}</span>
    ),
  );
}

function BlockView({ block }: { block: Block }) {
  switch (block.type) {
    case "paragraph":
      return (
        <p className={READ}>
          <Prose spans={block.spans} />
        </p>
      );
    case "list":
      return (
        <div className={READ}>
          <h3 className="pb-1 font-sans text-base font-semibold">{block.title}</h3>
          <ul className="list-disc space-y-1 pl-5">
            {block.items.map((item, i) => (
              <li key={i}>
                <Prose spans={item} />
                {block.title === "Next questions" && <FollowUp spans={item} />}
              </li>
            ))}
          </ul>
        </div>
      );
    case "finding":
      return (
        <div className={READ}>
          <h3 className="font-sans text-base font-semibold">
            <Prose spans={block.title} /> {/* Recommendations refer to it. */}
            <span className="font-normal text-muted">({block.id})</span>
          </h3>
          <p>
            <Prose spans={block.statement} />
          </p>
          {block.caveats.map((caveat) => (
            <p
              key={caveat}
              className="mt-2 border-l-2 border-edge pl-3 font-sans text-sm text-muted"
            >
              {caveat}
            </p>
          ))}
        </div>
      );
    case "chart":
      return <ChartView block={block} />;
    case "table":
      return <TableView table={block} />;
    case "code":
      return (
        <div className="space-y-2">
          <h3 className="font-semibold">
            <Prose spans={block.title} />
          </h3>
          <Sql code={block.code} />
        </div>
      );
  }
}

function ChartView({ block }: { block: ChartBlock }) {
  const { open } = use(TraceContext);
  return (
    <figure className="space-y-3">
      <figcaption className="font-semibold">{block.title}</figcaption>
      <Chart spec={block.spec} onPick={open} />
    </figure>
  );
}

/** A next question can be the next investigation. */
function FollowUp({ spans }: { spans: Span[] }) {
  const as_of = use(AsOf);
  const objective = spans.map((s) => s.text).join("");
  return (
    <>
      {" "}
      <Link
        className="link font-sans text-base whitespace-nowrap"
        href={{ pathname: "/investigations", query: { objective, as_of } }}
      >
        Investigate this
      </Link>
    </>
  );
}

function TableView({ table }: { table: TableBlock }) {
  return (
    <div className="space-y-2">
      <DataTable
        caption={
          <>
            {table.title} <Prose spans={table.evidence} />
          </>
        }
        columns={table.columns}
        rows={table.rows.map((row) =>
          row.map((cell, i) =>
            cell.metric_id ? (
              <Traced key={i} kind="metric" id={cell.metric_id} quiet>
                {cell.text}
              </Traced>
            ) : (
              <Cell key={i} text={cell.text} />
            ),
          ),
        )}
      />
      {table.note && <p className="text-sm text-muted">{table.note}</p>}
    </div>
  );
}
