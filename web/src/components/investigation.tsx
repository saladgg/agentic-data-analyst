"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect } from "react";
import { ErrorNote } from "@/components/error-note";
import { ApprovePlan, Questions, Replies } from "@/components/oversight";
import { ReportView } from "@/components/report";
import { StatusText } from "@/components/status-text";
import { api, type Run } from "@/lib/api";
import { dayText } from "@/lib/dates";
import { finished, follow, type LiveRun, progress, type StepState } from "@/lib/runs";

const POLL_MS = 2000;

export function Investigation({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const queryKey = ["run", id];
  const live = useQuery({
    queryKey,
    queryFn: () => follow(id, queryClient.getQueryData<LiveRun>(queryKey)),
    refetchInterval: ({ state }) =>
      state.data && finished(state.data.run.status) ? false : POLL_MS,
    // A poll that fails is tried again by the next one.
    retry: false,
  });

  const objective = live.data?.run.objective;
  useEffect(() => {
    // Tells several open investigations apart.
    if (objective) document.title = `${objective} | Analyst`;
  }, [objective]);

  if (!live.data) {
    return live.isError ? (
      <ErrorNote error={live.error} />
    ) : (
      <p className="text-muted">Loading the investigation…</p>
    );
  }
  const { run, plan, steps, metrics, oversight } = live.data;
  const done = finished(run.status);
  const asked = run.status === "needs_input" && oversight.clarification;
  const undecided =
    run.status === "awaiting_approval" &&
    oversight.approvals.find((approval) => !approval.decision);
  return (
    <article className="space-y-8">
      <header className="max-w-3xl space-y-2">
        <h1 className="text-2xl font-semibold">{run.objective}</h1>
        <div className="flex flex-wrap gap-x-5">
          <p role="status">
            <StatusText status={run.status} />
            {run.cancel_requested && !done && ". Stopping after the current step."}
          </p>
          <p className="text-muted">Counting back from {dayText(run.as_of)}</p>
        </div>
      </header>
      {live.isError && <ErrorNote error={live.error} />}
      {run.error && (
        <div role="alert" className="max-w-3xl border-l-4 border-bad bg-mist px-4 py-3">
          <p className="font-medium">{run.error.message}</p>
          <p className="mt-1 text-sm text-muted">Error code: {run.error.code}</p>
        </div>
      )}
      {done && run.status !== "completed" && <StartAgain run={run} />}
      {!done && <Steps {...{ plan, steps, metrics }} />}
      {!done && metrics.length > 0 && (
        <p className="text-muted">
          These are early figures. They are checked before the report is written.
        </p>
      )}
      {asked && <Questions id={id} asked={asked} />}
      {undecided && <ApprovePlan key={undecided.id} id={id} approval={undecided} />}
      {/* Rejecting the plan is how to stop a run that waits with one. */}
      {!done && !run.cancel_requested && !undecided && <Cancel id={id} />}
      {run.status === "completed" && <ReportView runId={id} />}
      {/* A report has its own account of the method. */}
      {done && run.status !== "completed" && plan && (
        <details className="border-t border-line pt-4">
          <summary className="py-2 font-medium">How it was done</summary>
          <Steps {...{ plan, steps, metrics }} />
        </details>
      )}
      {done && <Replies {...oversight} />}
    </article>
  );
}

function StartAgain({ run }: { run: Run }) {
  const query = {
    objective: run.objective,
    as_of: run.as_of,
    ...(run.plan_approval && { approve: "plan" }),
  };
  return (
    <Link className="button" href={{ pathname: "/investigations", query }}>
      Change it and try again
    </Link>
  );
}

function Cancel({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const cancel = useMutation({
    mutationFn: () => api.cancel(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["run", id] }),
  });
  return (
    <div className="space-y-3">
      <button
        type="button"
        className="button"
        disabled={cancel.isPending || cancel.isSuccess}
        onClick={() => cancel.mutate()}
      >
        {cancel.isIdle || cancel.isError ? "Cancel" : "Cancelling…"}
      </button>
      {cancel.isError && <ErrorNote error={cancel.error} />}
    </div>
  );
}

const STATE: Record<StepState, { word: string; mark: string; colour: string }> = {
  waiting: { word: "Waiting", mark: "", colour: "border-edge" },
  running: {
    word: "Running",
    mark: "",
    colour: "border-plum bg-plum-tint motion-safe:animate-pulse",
  },
  completed: { word: "Done", mark: "✓", colour: "border-plum bg-plum text-on-plum" },
  failed: { word: "Failed", mark: "×", colour: "border-bad text-bad" },
};

function Steps({ plan, steps, metrics }: Pick<LiveRun, "plan" | "steps" | "metrics">) {
  const items = progress(plan, steps, metrics);
  if (!plan || items.length === 0) return null;
  return (
    <div className="max-w-3xl space-y-5">
      <p className="font-read text-lg">{plan.objective_restated}</p>
      <ol className="space-y-4" aria-label="Steps">
        {items.map((step) => {
          const { word, mark, colour } = STATE[step.state];
          return (
            <li key={step.id} className="grid grid-cols-[1.5rem_1fr] gap-x-3">
              <span
                aria-hidden
                className={`mt-0.5 grid size-5 place-items-center rounded-full border-2 text-xs font-bold ${colour}`}
              >
                {mark}
              </span>
              <div>
                <p>
                  {step.text}{" "}
                  <span className="text-sm text-muted">({word.toLowerCase()})</span>
                </p>
                {step.result && <p className="font-semibold">{step.result}</p>}
                {step.error && <p className="text-sm text-bad">{step.error}</p>}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
