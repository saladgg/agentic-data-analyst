import "server-only";
import { randomUUID } from "node:crypto";
import { getConfig } from "@/server/config";
import { fromThisApp } from "@/server/origin";
import { readSession } from "@/server/session";

/**
 * The browser's only way to the API (WEB-2). Adds the API key, which never
 * leaves this process, and forwards the routes the app uses and no others.
 */

const RUN = "runs/[0-9a-f-]{36}";

/** Method, path under /api/v1/, and the query parameters passed on. */
const ROUTES: [method: string, path: RegExp, params: string[]][] = [
  ["POST", /^query$/, []],
  ["POST", /^query\/next$/, []],
  ["GET", /^catalogue$/, []],
  ["GET", /^runs$/, ["limit", "status"]],
  ["POST", /^runs$/, []],
  ["GET", new RegExp(`^${RUN}$`), []],
  ["GET", new RegExp(`^${RUN}/(plan|steps|findings|metrics|oversight)$`), []],
  ["GET", new RegExp(`^${RUN}/events$`), ["after"]],
  ["GET", new RegExp(`^${RUN}/evidence/[0-9a-f-]{36}$`), []],
  ["GET", new RegExp(`^${RUN}/report$`), ["profile", "format"]],
  ["POST", new RegExp(`^${RUN}/report$`), ["profile"]],
  ["POST", new RegExp(`^${RUN}/(cancel|input)$`), []],
  ["POST", new RegExp(`^${RUN}/approvals/[0-9a-f-]{36}$`), []],
];

const RESPONSE_HEADERS = [
  "content-type",
  "content-disposition",
  "content-security-policy",
  "retry-after",
  "x-request-id",
];
const MAX_BODY_BYTES = 64 * 1024;
// Two model calls and a query can take a while.
const TIMEOUT_MS = 120_000;

/** An error in the API's own shape, so the browser handles one kind. */
export function problem(status: number, code: string, detail: string): Response {
  return Response.json(
    { detail, code, request_id: randomUUID() },
    { status, headers: { "cache-control": "no-store" } },
  );
}

export async function forward(
  request: Request,
  path: string,
  cookie: string | undefined,
): Promise<Response> {
  if ((await readSession(cookie)) === null) {
    return problem(401, "signed_out", "Your session has ended. Sign in again.");
  }
  const route = ROUTES.find(([m, p]) => m === request.method && p.test(path));
  if (!route) return problem(404, "not_found", "There is nothing at this address.");
  if (request.method !== "GET" && !fromThisApp(request)) {
    return problem(403, "wrong_origin", "This request didn't come from the app.");
  }

  const { apiBaseUrl, apiKey } = getConfig();
  const target = new URL(`${apiBaseUrl}/api/v1/${path}`);
  const asked = new URL(request.url).searchParams;
  for (const name of route[2]) {
    const value = asked.get(name);
    if (value !== null) target.searchParams.set(name, value);
  }
  const headers = new Headers({ "x-api-key": apiKey });
  const idempotencyKey = request.headers.get("idempotency-key");
  if (idempotencyKey) headers.set("idempotency-key", idempotencyKey);

  let body: string | undefined;
  if (request.method === "POST") {
    if (Number(request.headers.get("content-length") ?? 0) > MAX_BODY_BYTES) {
      return problem(413, "request_too_large", "That is too long to send.");
    }
    body = (await request.text()) || undefined;
    if (body && Buffer.byteLength(body) > MAX_BODY_BYTES) {
      return problem(413, "request_too_large", "That is too long to send.");
    }
    if (body) headers.set("content-type", "application/json");
  }

  let answer: Response;
  try {
    answer = await fetch(target, {
      method: request.method,
      headers,
      body,
      cache: "no-store",
      redirect: "manual",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(TIMEOUT_MS)]),
    });
  } catch (error) {
    console.error(`${request.method} ${path}: the API didn't answer`, error);
    return problem(
      502,
      "api_unreachable",
      "The analysis service isn't answering. Try again in a moment.",
    );
  }
  if (answer.status === 401) {
    // The app's key is at fault, not the person's session.
    console.error("The API refused API_KEY");
    return problem(
      502,
      "api_key_refused",
      "The app isn't set up correctly: the API refused its key.",
    );
  }

  const kept = new Headers({
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
  });
  for (const name of RESPONSE_HEADERS) {
    const value = answer.headers.get(name);
    if (value !== null) kept.set(name, value);
  }
  return new Response(answer.body, { status: answer.status, headers: kept });
}
