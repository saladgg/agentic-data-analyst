import createClient from "openapi-fetch";
import type { components, paths } from "@/lib/schema";

/**
 * Calls to this app's own /api/v1 (server/forward.ts), typed from the API's
 * OpenAPI schema.
 */

type Schemas = components["schemas"];
export type Answer = Schemas["QueryResponse"];
export type Run = Schemas["RunResponse"];
export type RunListItem = Schemas["RunListItem"];
export type Catalogue = Schemas["CatalogueResponse"];
export type RunStatus = Run["status"];
export type Plan = Schemas["PlanOut"];
export type PlanStep = Schemas["PlanStepOut"];
export type Step = Schemas["StepOut"];
export type Metric = Schemas["MetricOut"];
export type Oversight = Schemas["OversightResponse"];
export type Clarification = Schemas["ClarificationOut"];
export type Approval = Schemas["ApprovalOut"];
export type Evidence = Schemas["EvidenceDetail"];
export type Report = Schemas["Report"];
export type Profile = Schemas["Profile"];
export type Section = Report["sections"][number];
export type Block = Section["blocks"][number];
export type Span = Schemas["Span"];
export type ChartBlock = Extract<Block, { type: "chart" }>;
export type TableBlock = Extract<Block, { type: "table" }>;

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly requestId?: string,
  ) {
    super(message);
  }
}

const client = createClient<paths>({
  baseUrl: typeof window === "undefined" ? "" : window.location.origin,
  // Looked up on each call, so tests can replace it.
  fetch: (request) => globalThis.fetch(request),
});

export function toError(body: unknown, response: Response): ApiError {
  const { detail, code, request_id, errors } = (body ?? {}) as Record<string, unknown>;
  let message =
    typeof detail === "string"
      ? detail
      : `The service failed (HTTP ${response.status}).`;
  if (Array.isArray(errors) && errors.length > 0) {
    message = errors
      .map((e: { msg?: string }) => (e.msg ?? "").replace(/^Value error, /, ""))
      .filter(Boolean)
      .join("; ");
  }
  const wait = response.headers.get("retry-after");
  if (response.status === 429 && wait) message += ` Try again in ${wait} s.`;
  return new ApiError(
    message,
    response.status,
    typeof code === "string" ? code : undefined,
    typeof request_id === "string" ? request_id : undefined,
  );
}

/** Replaced in tests: jsdom can't navigate. */
export const browser = {
  go: (url: string) => window.location.assign(url),
};

async function read<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  let result;
  try {
    result = await call;
  } catch {
    throw new ApiError("The app can't be reached. Check your connection.", 0);
  }
  if (result.data !== undefined && result.response.ok) return result.data;
  const error = toError(result.error, result.response);
  if (error.code === "signed_out") {
    const { pathname, search } = window.location;
    browser.go(`/sign-in?next=${encodeURIComponent(pathname + search)}`);
  }
  throw error;
}

const run = (run_id: string) => ({ params: { path: { run_id } } });

export const RUNS = 100;

export const api = {
  ask: (question: string, explain: boolean) =>
    read(client.POST("/api/v1/query", { body: { question, explain } })),
  nextPage: (cursor: string) =>
    read(client.POST("/api/v1/query/next", { body: { cursor } })),
  catalogue: () => read(client.GET("/api/v1/catalogue")),

  /** The newest ``RUNS``, which is as many as the API lists. */
  runs: async () =>
    (await read(client.GET("/api/v1/runs", { params: { query: { limit: RUNS } } })))
      .runs,
  /** The key makes a repeated submission return the first one's run. */
  startRun: (objective: string, as_of: string, plan_approval: boolean, key: string) =>
    read(
      client.POST("/api/v1/runs", {
        body: { objective, as_of, plan_approval },
        params: { header: { "Idempotency-Key": key } },
      }),
    ),
  run: (id: string) => read(client.GET("/api/v1/runs/{run_id}", run(id))),
  plan: async (id: string) =>
    (await read(client.GET("/api/v1/runs/{run_id}/plan", run(id)))).current,
  steps: async (id: string) =>
    (await read(client.GET("/api/v1/runs/{run_id}/steps", run(id)))).steps,
  events: (id: string, after: number) =>
    read(
      client.GET("/api/v1/runs/{run_id}/events", {
        params: { path: { run_id: id }, query: { after } },
      }),
    ),
  cancel: (id: string) => read(client.POST("/api/v1/runs/{run_id}/cancel", run(id))),
  oversight: (id: string) =>
    read(client.GET("/api/v1/runs/{run_id}/oversight", run(id))),
  answer: (id: string, answers: string[]) =>
    read(client.POST("/api/v1/runs/{run_id}/input", { ...run(id), body: { answers } })),
  decide: (
    id: string,
    approval_id: string,
    decision: "approve" | "reject",
    comment: string | null,
  ) =>
    read(
      client.POST("/api/v1/runs/{run_id}/approvals/{approval_id}", {
        params: { path: { run_id: id, approval_id } },
        body: { decision, comment },
      }),
    ),
  metrics: async (id: string) =>
    (await read(client.GET("/api/v1/runs/{run_id}/metrics", run(id)))).metrics,
  evidence: (id: string, evidence_id: string) =>
    read(
      client.GET("/api/v1/runs/{run_id}/evidence/{evidence_id}", {
        params: { path: { run_id: id, evidence_id } },
      }),
    ),
  /** A profile the run has no report of yet is made from the stored one. */
  report: async (id: string, profile: Profile): Promise<Report> => {
    const params = { params: { path: { run_id: id }, query: { profile } } };
    try {
      // JSON, as no format is asked for; the schema also lists the downloads.
      return (await read(client.GET("/api/v1/runs/{run_id}/report", params))) as Report;
    } catch (error) {
      if (!(error instanceof ApiError && error.code === "report_not_found"))
        throw error;
      return read(client.POST("/api/v1/runs/{run_id}/report", params));
    }
  },
  downloadUrl: (id: string, profile: Profile, format: "markdown" | "html") =>
    `/api/v1/runs/${id}/report?profile=${profile}&format=${format}`,
};
