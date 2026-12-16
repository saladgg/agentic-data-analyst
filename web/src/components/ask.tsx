"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { type SubmitEvent, useMemo, useRef, useState } from "react";
import { Chart } from "@/components/chart";
import { ErrorNote } from "@/components/error-note";
import { ResultRows, Sql } from "@/components/result-rows";
import { type Answer, api, type Catalogue } from "@/lib/api";
import { answerChart, inOrder, isLine } from "@/lib/chart";
import { timeText } from "@/lib/dates";
import {
  cellText,
  chartColumns,
  columnName,
  columnsOf,
  isId,
  type Row,
} from "@/lib/table";

interface Asked {
  question: string;
  answer: Answer;
  at: number;
}
export const ASKED = ["asked"];
const KEPT = 20;

/** Questions and their answers, the newest first. */
export function Ask() {
  const [explain, setExplain] = useState(true);
  const field = useRef<HTMLInputElement>(null);
  const queryClient = useQueryClient();
  // Still here after a visit to another page: asking again costs money.
  const [thread, setThread] = useState(
    () => queryClient.getQueryData<Asked[]>(ASKED) ?? [],
  );
  const catalogue = useQuery({
    queryKey: ["catalogue"],
    queryFn: api.catalogue,
    staleTime: Infinity,
  });

  function keep(next: Asked[]) {
    queryClient.setQueryData(ASKED, next);
    setThread(next);
  }
  const ask = useMutation({
    mutationFn: (question: string) => api.ask(question, explain),
    onSuccess: (answer, question) => {
      keep([{ question, answer, at: Date.now() }, ...thread].slice(0, KEPT));
      // The question heads its answer now.
      if (field.current) field.current.value = "";
    },
  });

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const question = String(new FormData(event.currentTarget).get("question")).trim();
    if (question && !ask.isPending) ask.mutate(question);
  }

  const fresh = thread.length === 0 && !ask.isPending;
  return (
    <div className="space-y-10">
      <form onSubmit={submit} className="max-w-3xl space-y-3">
        <label htmlFor="question" className="block text-2xl font-semibold">
          What do you want to know?
        </label>
        <div className="flex gap-3 max-sm:flex-col">
          <input
            ref={field}
            id="question"
            name="question"
            required
            autoComplete="off"
            className="field min-h-12 text-lg"
            placeholder="Type a question about your data"
          />
          <button
            type="submit"
            className="button button-main min-w-24"
            disabled={ask.isPending}
          >
            {ask.isPending ? "Asking…" : "Ask"}
          </button>
        </div>
        <label className="flex min-h-11 w-fit items-center gap-2">
          <input
            type="checkbox"
            className="size-5 accent-plum"
            checked={explain}
            onChange={(e) => setExplain(e.target.checked)}
          />
          Explain the result
        </label>
      </form>

      {/* Announced: that it is working and done, not the whole table. */}
      <div role="status" className={ask.isPending ? "space-y-2" : "sr-only"}>
        {ask.isPending && (
          <>
            <p className="text-xl font-semibold">{ask.variables}</p>
            <p className="text-muted motion-safe:animate-pulse">
              Writing and running the query…
            </p>
          </>
        )}
        {ask.isSuccess && <p>The answer is below.</p>}
      </div>
      {ask.isError && (
        <div className="max-w-3xl">
          <ErrorNote error={ask.error} />
        </div>
      )}

      {thread.length > 0 && (
        <div>
          {thread.map((asked) => (
            <Result key={asked.at} {...asked} />
          ))}
          <button
            type="button"
            className="link min-h-11"
            onClick={() => {
              keep([]);
              ask.reset();
              field.current?.focus();
            }}
          >
            {thread.length === 1 ? "Clear this answer" : "Clear these answers"}
          </button>
        </div>
      )}

      {catalogue.data && fresh && (
        <div className="grid gap-x-16 gap-y-10 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
          <Examples catalogue={catalogue.data} onAsk={ask.mutate} />
          <section aria-labelledby="data" className="space-y-4">
            <h2 id="data" className="text-lg font-semibold">
              What you can ask about
            </h2>
            <Tables catalogue={catalogue.data} />
          </section>
        </div>
      )}
      {catalogue.data && !fresh && (
        <details className="border-t border-line pt-3">
          <summary className="py-2 font-medium">What you can ask about</summary>
          <div className="pt-3">
            <Tables catalogue={catalogue.data} />
          </div>
        </details>
      )}
    </div>
  );
}

/** The operator's example questions, or ones any table can answer. */
function Examples({
  catalogue: { questions, tables },
  onAsk,
}: {
  catalogue: Catalogue;
  onAsk: (question: string) => void;
}) {
  const shown =
    questions.length > 0
      ? questions.slice(0, 6)
      : tables
          .slice(0, 3)
          .map((t) => `How many ${t.name.replaceAll("_", " ")} are there?`);
  if (shown.length === 0) return null;
  return (
    <section aria-labelledby="examples" className="space-y-4">
      <h2 id="examples" className="text-lg font-semibold">
        Try one of these
      </h2>
      <ul className="border-t border-line">
        {shown.map((question) => (
          <li key={question} className="border-b border-line">
            <button
              type="button"
              className="min-h-12 w-full py-2 text-left font-medium text-plum hover:underline hover:underline-offset-4"
              onClick={() => onAsk(question)}
            >
              {question}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Tables({ catalogue: { tables } }: { catalogue: Catalogue }) {
  if (tables.length === 0) {
    return <p className="text-muted">There is no data you may query yet.</p>;
  }
  return (
    <dl className="grid gap-x-10 gap-y-5 sm:grid-cols-2">
      {tables.map((table) => (
        <div key={table.name}>
          <dt className="font-semibold">{columnName(table.name)}</dt>
          {table.description && <dd>{table.description}</dd>}
          <dd className="text-muted">
            {table.columns
              .filter((c) => !isId(c.name))
              .map((c) => c.name.replaceAll("_", " "))
              .join(", ")}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Result({ question, answer, at }: Asked) {
  const [pages, setPages] = useState([answer]);
  const more = useMutation({
    mutationFn: api.nextPage,
    onSuccess: (page) => setPages((shown) => [...shown, page]),
  });
  const cursor = pages.at(-1)?.next_cursor;
  const assumptions = answer.assumptions ?? [];
  const drawn = useMemo(() => {
    const columns = chartColumns(answer.result);
    // Part of a result would make a misleading chart.
    if (!columns || answer.truncated || answer.next_cursor) return null;
    const { label, measure } = columns;
    const rows = inOrder(answer.result, label, measure);
    return {
      rows,
      spec: answerChart(rows, label, measure),
      line: isLine(rows, label),
    };
  }, [answer]);
  const rows = drawn?.rows ?? pages.flatMap((p) => p.result);
  const figure = singleFigure(rows);

  return (
    <section
      aria-labelledby={`answer-${at}`}
      className="space-y-6 border-t border-line py-8"
    >
      <div className="max-w-[68ch] space-y-3">
        <h2 id={`answer-${at}`} className="text-xl font-semibold">
          {question}
        </h2>
        {figure && (
          <p className="text-5xl font-semibold tracking-tight break-all">{figure}</p>
        )}
        {answer.explanation && (
          <p className="font-read text-lg leading-relaxed whitespace-pre-line">
            {answer.explanation}
          </p>
        )}
      </div>
      <div
        className={
          drawn
            ? "grid items-start gap-x-12 gap-y-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]"
            : ""
        }
      >
        {drawn && <Chart spec={drawn.spec} />}
        {!figure && (
          <div className="min-w-0 space-y-3">
            <ResultRows rows={rows} caption="The result" bounded={drawn?.line} />
            {cursor ? (
              <div className="flex flex-wrap items-center gap-4">
                <button
                  type="button"
                  className="button"
                  disabled={more.isPending}
                  onClick={() => more.mutate(cursor)}
                >
                  {more.isPending ? "Loading…" : "Show more rows"}
                </button>
                <p className="text-muted">
                  Showing the first {rows.length}; there are more.
                </p>
              </div>
            ) : (
              <p className="text-sm text-muted">
                {rows.length === 1 ? "1 row" : `${rows.length} rows`}
                {pages.at(-1)?.truncated &&
                  ". The query matched more; narrow the question to see the rest"}
                .
              </p>
            )}
            {more.isError && <ErrorNote error={more.error} />}
          </div>
        )}
      </div>
      {assumptions.length > 0 && (
        <div className="max-w-[68ch]">
          <h3 className="font-semibold">Assumed</h3>
          <ul className="list-disc space-y-1 pl-5">
            {assumptions.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap items-start gap-x-8 gap-y-2">
        <Link
          className="link py-2 font-medium"
          href={{ pathname: "/investigations", query: { objective: question } }}
        >
          Investigate this further
        </Link>
        <details className="min-w-0 open:w-full">
          <summary className="py-2 font-medium">The query behind it</summary>
          <div className="space-y-2 pt-2">
            <Sql code={answer.sql} />
            {answer.executed_at && (
              <p className="text-sm text-muted">
                Ran {timeText(answer.executed_at)}
                {answer.source === "cache" && "; this is a stored answer"}.
              </p>
            )}
          </div>
        </details>
      </div>
    </section>
  );
}

/** The number, when that is all there is: a table of one cell says less. */
function singleFigure(rows: Row[]): string | null {
  const [row, ...others] = rows;
  const [column, ...more] = columnsOf(rows);
  if (!row || others.length > 0 || !column?.numeric || more.length > 0) return null;
  return cellText(row[column.name], column.name);
}
