"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useEffect, useState } from "react";
import { ErrorNote } from "@/components/error-note";
import { type Approval, api, type Clarification, type Oversight } from "@/lib/api";
import { timeLeft, timeText } from "@/lib/dates";

/** What a run waits for, and the replies it got (API: HITL-1, HITL-2). */

const TICK_MS = 15_000;

/** A reply either counts or comes too late; the run's state says which. */
function useReply<T>(id: string, send: (reply: T) => Promise<unknown>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: send,
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["run", id] }),
  });
}

function Countdown({ until }: { until: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, []);
  const left = timeLeft(until, now);
  return (
    <p className="text-sm text-muted">
      {left
        ? `Cancelled in ${left} if nobody replies.`
        : "The time to reply is over. This investigation is being cancelled."}
    </p>
  );
}

const OWN = Symbol("in their own words");
/** The option's text, OWN, or null while the question is open. */
type Choice = { option: string | typeof OWN | null; own: string };

export function Questions({ id, asked }: { id: string; asked: Clarification }) {
  const [choices, setChoices] = useState<Choice[]>(() =>
    asked.questions.map(() => ({ option: null, own: "" })),
  );
  const answer = useReply(id, (answers: string[]) => api.answer(id, answers));
  const choose = (index: number, change: Partial<Choice>) =>
    setChoices((all) => all.map((c, i) => (i === index ? { ...c, ...change } : c)));

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const answers = choices.map(({ option, own }) =>
      option === OWN ? own.trim() : (option ?? ""),
    );
    if (answers.every(Boolean)) answer.mutate(answers);
  }

  return (
    <form onSubmit={submit} className="max-w-3xl space-y-6">
      <p>
        This can be read in more than one way. Your answer decides what is measured.
      </p>
      {asked.questions.map((question, index) => {
        const { option, own } = choices[index]!;
        const radio = (value: string | typeof OWN) => ({
          type: "radio",
          name: `question-${index}`,
          required: true,
          className: "size-5 shrink-0 accent-plum",
          checked: option === value,
          onChange: () => choose(index, { option: value }),
        });
        return (
          <fieldset key={index} className="space-y-1">
            <legend className="pb-1 text-lg font-semibold">{question.text}</legend>
            {question.options.map((text, n) => (
              <label key={n} className="flex min-h-11 items-center gap-3">
                <input {...radio(text)} />
                {text}
              </label>
            ))}
            <div className="flex flex-wrap items-center gap-x-3">
              <label className="flex min-h-11 items-center gap-3">
                <input {...radio(OWN)} />
                Something else
              </label>
              <input
                type="text"
                aria-label={`Your own answer: ${question.text}`}
                className="field min-h-11 min-w-48 flex-1"
                maxLength={500}
                required={option === OWN}
                value={own}
                onChange={(e) => choose(index, { option: OWN, own: e.target.value })}
              />
            </div>
          </fieldset>
        );
      })}
      <button
        type="submit"
        className="button button-main"
        disabled={answer.isPending || answer.isSuccess}
      >
        {answer.isPending ? "Sending…" : "Continue"}
      </button>
      <Countdown until={asked.expires_at} />
      {answer.isError && <ErrorNote error={answer.error} />}
    </form>
  );
}

/** Goes below the plan's steps, which are what is being approved. */
export function ApprovePlan({ id, approval }: { id: string; approval: Approval }) {
  const [comment, setComment] = useState("");
  const decide = useReply(id, (decision: "approve" | "reject") =>
    api.decide(id, approval.id, decision, comment.trim() || null),
  );
  const busy = decide.isPending || decide.isSuccess;
  return (
    <section aria-labelledby="approve" className="max-w-3xl space-y-4">
      <h2 id="approve" className="text-xl font-semibold">
        Run this plan?
      </h2>
      <p>{approval.reason}</p>
      {approval.assumptions.length > 0 && (
        <div>
          <p className="font-medium">It assumes:</p>
          <ul className="list-disc pl-5">
            {approval.assumptions.map((assumption, n) => (
              <li key={n}>{assumption}</li>
            ))}
          </ul>
        </div>
      )}
      <p>
        Estimated cost: about {approval.estimated_tokens.toLocaleString("en-US")} model
        tokens, then the report’s text.
      </p>
      <div>
        <label htmlFor="comment" className="block pb-1 font-medium">
          Comment (optional, kept with the decision)
        </label>
        <input
          id="comment"
          type="text"
          className="field min-h-11"
          maxLength={500}
          value={comment}
          onChange={(e) => setComment(e.target.value)}
        />
      </div>
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          className="button button-main"
          disabled={busy}
          onClick={() => decide.mutate("approve")}
        >
          Approve and run
        </button>
        <button
          type="button"
          className="button"
          disabled={busy}
          onClick={() => decide.mutate("reject")}
        >
          Reject and stop
        </button>
      </div>
      <Countdown until={approval.expires_at} />
      {decide.isError && <ErrorNote error={decide.error} />}
    </section>
  );
}

const DECIDED: Record<NonNullable<Approval["decision"]>, string> = {
  approved: "Approved",
  rejected: "Rejected",
  expired: "Not decided in time",
  withdrawn: "Not decided: the investigation was cancelled",
};

/** What people were asked and said, once the run has finished. */
export function Replies({ clarification, approvals }: Oversight) {
  if (!clarification && approvals.length === 0) return null;
  return (
    <details className="border-t border-line pt-4">
      <summary className="py-2 font-medium">Questions and approvals</summary>
      <dl className="max-w-3xl space-y-4 pt-2">
        {clarification?.questions.map((question, n) => (
          <div key={n}>
            <dt className="font-medium">{question.text}</dt>
            <dd>{clarification.answers?.[n] ?? "Not answered"}</dd>
          </div>
        ))}
        {approvals.map((approval) => (
          <div key={approval.id}>
            <dt className="font-medium">
              Plan {approval.plan_version}, about{" "}
              {approval.estimated_tokens.toLocaleString("en-US")} tokens
            </dt>
            <dd>
              {approval.decision ? DECIDED[approval.decision] : "Not decided"}
              {approval.decided_at && `, ${timeText(approval.decided_at)}`}
            </dd>
            {approval.comment && <dd className="text-muted">{approval.comment}</dd>}
          </div>
        ))}
      </dl>
    </details>
  );
}
