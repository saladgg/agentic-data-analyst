// @vitest-environment node
import { NextRequest } from "next/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ORIGIN, RUN_ID, serverWith, SIGN_IN } from "./server";

const OPEN = { ...SIGN_IN, OIDC_ISSUER: "", OIDC_CLIENT_ID: "" };
const upstream = vi.fn<typeof fetch>();

beforeEach(() => {
  upstream
    .mockReset()
    .mockImplementation(async () =>
      Response.json(
        { ok: true },
        { headers: { "x-request-id": "r1", server: "uvicorn", "set-cookie": "a=b" } },
      ),
    );
  vi.stubGlobal("fetch", upstream);
  vi.spyOn(console, "error").mockImplementation(() => {});
});

const get = (path: string) => new Request(`${ORIGIN}/api/v1/${path}`);
const post = (path: string, body?: string, headers: Record<string, string> = {}) =>
  new Request(`${ORIGIN}/api/v1/${path}`, {
    method: "POST",
    body,
    headers: { origin: ORIGIN, host: "app.test", ...headers },
  });

describe("forward, signed in or in development", () => {
  it("adds the key, and keeps it and the API's other headers back", async () => {
    const { forward } = await serverWith(OPEN);
    const response = await forward(
      get(`runs/${RUN_ID}/events?after=3&x=1`),
      `runs/${RUN_ID}/events`,
      undefined,
    );

    const [url, init] = upstream.mock.calls[0]!;
    expect(String(url)).toBe(`http://api.test/api/v1/runs/${RUN_ID}/events?after=3`);
    expect(new Headers(init?.headers).get("x-api-key")).toBe("the-api-key");
    expect(await response.json()).toEqual({ ok: true });
    const headers = Object.fromEntries(response.headers);
    expect(Object.keys(headers).sort()).toEqual([
      "cache-control",
      "content-type",
      "x-content-type-options",
      "x-request-id",
    ]);
    expect(JSON.stringify(headers)).not.toContain("the-api-key");
  });

  it("passes on the body and the idempotency key, not other headers", async () => {
    const { forward } = await serverWith(OPEN);
    const request = post("runs", '{"objective":"x"}', {
      "idempotency-key": "once",
      "x-api-key": "mine",
      cookie: "c=d",
    });
    await forward(request, "runs", undefined);
    const init = upstream.mock.calls[0]![1]!;
    expect(init.body).toBe('{"objective":"x"}');
    expect(Object.fromEntries(new Headers(init.headers))).toEqual({
      "content-type": "application/json",
      "idempotency-key": "once",
      "x-api-key": "the-api-key",
    });
  });

  it.each([
    ["GET", "health/ready"],
    ["GET", "query"],
    ["GET", `runs/${RUN_ID}/../../health`],
    ["GET", `runs/${RUN_ID}/report/../../x`],
    ["POST", `runs/${RUN_ID}`],
    ["GET", "runs/1"],
    ["GET", `runs/${RUN_ID}/input`],
    ["POST", `runs/${RUN_ID}/approvals/1`],
  ])("doesn't forward %s %s", async (method, path) => {
    const { forward } = await serverWith(OPEN);
    const request = method === "GET" ? get("x") : post("x");
    expect((await forward(request, path, undefined)).status).toBe(404);
    expect(upstream).not.toHaveBeenCalled();
  });

  it.each([undefined, "https://elsewhere.test", "null"])(
    "refuses a POST from origin %s",
    async (origin) => {
      for (const env of [OPEN, SIGN_IN]) {
        const { forward, sealSession } = await serverWith(env);
        const request = post("query", "{}");
        if (origin) request.headers.set("origin", origin);
        else request.headers.delete("origin");
        const cookie = env === SIGN_IN ? await sealSession({ name: "Ann" }) : undefined;
        const response = await forward(request, "query", cookie);
        expect([response.status, (await response.json()).code]).toEqual([
          403,
          "wrong_origin",
        ]);
      }
      expect(upstream).not.toHaveBeenCalled();
    },
  );

  it("refuses a body that is too large, declared or not", async () => {
    const { forward } = await serverWith(OPEN);
    const large = "x".repeat(64 * 1024 + 1);
    expect((await forward(post("query", large), "query", undefined)).status).toBe(413);
    expect(
      (
        await forward(
          post("query", "x", { "content-length": "999999" }),
          "query",
          undefined,
        )
      ).status,
    ).toBe(413);
    expect(upstream).not.toHaveBeenCalled();
  });

  it("keeps the API's errors as they are", async () => {
    upstream.mockResolvedValue(
      Response.json(
        { detail: "Slow down.", code: "rate_limited" },
        { status: 429, headers: { "retry-after": "7" } },
      ),
    );
    const { forward } = await serverWith(OPEN);
    const response = await forward(post("query", "{}"), "query", undefined);
    expect(response.status).toBe(429);
    expect(response.headers.get("retry-after")).toBe("7");
    expect(await response.json()).toEqual({
      detail: "Slow down.",
      code: "rate_limited",
    });
  });

  it("explains an API that doesn't answer or refuses the key", async () => {
    const { forward } = await serverWith(OPEN);
    upstream.mockRejectedValueOnce(new Error("ECONNREFUSED"));
    const down = await forward(
      post(`runs/${RUN_ID}/cancel`),
      `runs/${RUN_ID}/cancel`,
      undefined,
    );
    expect([down.status, (await down.json()).code]).toEqual([502, "api_unreachable"]);
    upstream.mockResolvedValueOnce(Response.json({}, { status: 401 }));
    const refused = await forward(get("runs"), "runs", undefined);
    expect([refused.status, (await refused.json()).code]).toEqual([
      502,
      "api_key_refused",
    ]);
  });
});

describe("with sign-in on", () => {
  it("answers only those signed in, through the route", async () => {
    const { api, sealSession, sealAttempt } = await serverWith(SIGN_IN);
    const call = (session?: string) =>
      api.GET(
        new NextRequest(`${ORIGIN}/api/v1/runs`, {
          headers: session ? { cookie: `session=${session}` } : {},
        }),
        { params: Promise.resolve({ path: ["runs"] }) },
      );
    const attempt = await sealAttempt({
      state: "s",
      nonce: "n",
      verifier: "v",
      next: "/",
    });
    for (const cookie of [undefined, "made-up", attempt]) {
      const response = await call(cookie);
      expect([response.status, (await response.json()).code]).toEqual([
        401,
        "signed_out",
      ]);
    }
    expect(upstream).not.toHaveBeenCalled();
    expect((await call(await sealSession({ name: "Ann" }))).status).toBe(200);
  });
});
