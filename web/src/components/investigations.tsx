"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type SubmitEvent, useRef, useState } from "react";
import { ErrorNote } from "@/components/error-note";
import { StatusText } from "@/components/status-text";
import { ApiError, api, type RunListItem, RUNS } from "@/lib/api";
import { dayText, timeText, today } from "@/lib/dates";
import { finished } from "@/lib/runs";

/** The API's errors in this page's words; a 404 is AGENT_ENABLED=false. */
function explained(error: Error): Error {
  // The API names its field; the form doesn't.
  error.message = error.message.replace(/^objective must/, "The question must");
  const absent = error instanceof ApiError && error.code === "not_found";
  return absent
    ? new Error(
        "This service doesn’t run investigations. Its operator can turn them on.",
      )
    : error;
}

export function Investigations() {
  const router = useRouter();
  const again = useSearchParams();
  const key = useRef<{ form: string; id: string }>(null);
  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs, staleTime: 0 });
  const start = useMutation({
    mutationFn: (asked: { objective: string; asOf: string; approve: boolean }) => {
      const { objective, asOf, approve } = asked;
      // The same form sent twice (a double click, a lost reply) is one run.
      const form = JSON.stringify([objective, asOf, approve]);
      if (key.current?.form !== form) key.current = { form, id: crypto.randomUUID() };
      return api.startRun(objective, asOf, approve, key.current.id);
    },
    onSuccess: (run) => router.push(`/investigations/${run.id}`),
  });

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const objective = String(form.get("objective")).trim();
    if (!objective) return;
    const approve = form.has("approve");
    start.mutate({ objective, asOf: String(form.get("as_of")), approve });
  }

  return (
    <div className="gap-x-16 gap-y-12 max-lg:space-y-12 lg:grid lg:grid-cols-[22rem_minmax(0,1fr)]">
      <form onSubmit={submit} className="space-y-5 lg:sticky lg:top-6 lg:self-start">
        <div className="space-y-3">
          <label htmlFor="objective" className="block text-2xl font-semibold">
            What do you want to find out?
          </label>
          <textarea
            id="objective"
            name="objective"
            required
            rows={5}
            minLength={3}
            className="field text-lg"
            defaultValue={again.get("objective") ?? ""}
            placeholder="Compare monthly revenue by country for the last six months and identify the largest decline."
          />
        </div>
        <label className="flex min-h-11 items-center gap-3">
          <input
            type="checkbox"
            name="approve"
            className="size-5 shrink-0 accent-plum"
            defaultChecked={again.get("approve") === "plan"}
          />
          Let me approve the plan before it runs
        </label>
        <div className="flex flex-wrap items-end gap-4">
          <div>
            <label htmlFor="as_of" className="block pb-1 font-medium">
              Count back from
            </label>
            <input
              id="as_of"
              name="as_of"
              type="date"
              max={today()}
              required
              className="field min-h-11"
              defaultValue={again.get("as_of") ?? today()}
            />
          </div>
          <button
            type="submit"
            className="button button-main"
            disabled={start.isPending}
          >
            {start.isPending ? "Starting…" : "Investigate"}
          </button>
        </div>
        {start.isError && <ErrorNote error={explained(start.error)} />}
      </form>

      <section aria-labelledby="past" className="min-w-0 space-y-4">
        <h2 id="past" className="text-xl font-semibold">
          Investigations
        </h2>
        {runs.isPending && <p className="text-muted">Loading…</p>}
        {runs.isError && <ErrorNote error={explained(runs.error)} />}
        {runs.data?.length === 0 && (
          <p className="text-muted">None yet. Your first one will be listed here.</p>
        )}
        {runs.data && runs.data.length > 0 && <Past runs={runs.data} />}
      </section>
    </div>
  );
}

const SHOWN = {
  all: "All",
  open: "In progress",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
};
type Shown = keyof typeof SHOWN;

function Past({ runs }: { runs: RunListItem[] }) {
  const [words, setWords] = useState("");
  const [shown, setShown] = useState<Shown>("all");
  const wanted = words.trim().toLowerCase();
  const found = runs.filter(
    ({ status, objective, headline }) =>
      (shown === "all" || shown === (finished(status) ? status : "open")) &&
      `${objective} ${headline ?? ""}`.toLowerCase().includes(wanted),
  );
  return (
    <>
      <div className="flex flex-wrap gap-3">
        <input
          type="search"
          aria-label="Search investigations"
          placeholder="Search questions and findings"
          className="field min-h-11 min-w-48 flex-1"
          value={words}
          onChange={(e) => setWords(e.target.value)}
        />
        <select
          aria-label="Status"
          className="field min-h-11 w-auto!"
          value={shown}
          onChange={(e) => setShown(e.target.value as Shown)}
        >
          {Object.entries(SHOWN).map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </select>
      </div>
      <p role="status" className={found.length > 0 ? "sr-only" : "text-muted"}>
        {found.length === 0 ? "No investigation matches." : `${found.length} shown`}
      </p>
      <ul className="divide-y divide-line border-y border-line">
        {found.map((run) => (
          <li key={run.id} className="space-y-1 py-4">
            <div className="flex items-baseline justify-between gap-x-6">
              <Link
                href={`/investigations/${run.id}`}
                className="line-clamp-2 font-medium hover:text-plum hover:underline hover:underline-offset-4"
              >
                {run.objective}
              </Link>
              <span className="shrink-0 text-sm">
                <StatusText status={run.status} />
              </span>
            </div>
            {run.headline && (
              <p className="line-clamp-2 font-read text-[1.0625rem]">{run.headline}</p>
            )}
            <p className="text-sm text-muted">
              Started {timeText(run.created_at)}, counting back from{" "}
              {dayText(run.as_of)}
            </p>
          </li>
        ))}
      </ul>
      {runs.length >= RUNS && (
        <p className="text-sm text-muted">The newest {RUNS} are listed.</p>
      )}
    </>
  );
}
