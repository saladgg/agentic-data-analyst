// @vitest-environment node
import { exportJWK, generateKeyPair, SignJWT } from "jose";
import { NextRequest } from "next/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cookieOf, ORIGIN, serverWith, SIGN_IN } from "./server";

const ISSUER = "http://id.test";
const keys = await generateKeyPair("RS256");

/** An OpenID provider, as far as openid-client can tell. */
const provider = { nonce: "", claims: {} as object, logout: true, down: false };
let grant: URLSearchParams;

beforeEach(() => {
  Object.assign(provider, {
    nonce: "",
    claims: { name: "Ann Otieno" },
    logout: true,
    down: false,
  });
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.stubGlobal("fetch", async (input: string | URL | Request, init?: RequestInit) => {
    const { pathname } = new URL(input instanceof Request ? input.url : input);
    if (provider.down) throw new Error("ECONNREFUSED");
    if (pathname === "/.well-known/openid-configuration") {
      return Response.json({
        issuer: ISSUER,
        authorization_endpoint: `${ISSUER}/auth`,
        token_endpoint: `${ISSUER}/token`,
        jwks_uri: `${ISSUER}/keys`,
        ...(provider.logout && { end_session_endpoint: `${ISSUER}/logout` }),
      });
    }
    if (pathname === "/keys") {
      return Response.json({
        keys: [{ ...(await exportJWK(keys.publicKey)), alg: "RS256" }],
      });
    }
    grant = new URLSearchParams(String(init?.body));
    const id_token = await new SignJWT({ nonce: provider.nonce, ...provider.claims })
      .setProtectedHeader({ alg: "RS256" })
      .setIssuer(ISSUER)
      .setAudience("web")
      .setSubject("user-1")
      .setIssuedAt()
      .setExpirationTime("5m")
      .sign(keys.privateKey);
    return Response.json({ access_token: "at", token_type: "bearer", id_token });
  });
});

const at = (path: string, cookie = "") =>
  new NextRequest(`${ORIGIN}${path}`, { headers: { cookie } });
const to = (response: Response) => new URL(response.headers.get("location")!);

async function begin(next = "/investigations") {
  const server = await serverWith(SIGN_IN);
  const started = await server.login(
    at(`/auth/login?next=${encodeURIComponent(next)}`),
  );
  const attempt = `sign-in=${cookieOf(started, "sign-in")}`;
  provider.nonce = to(started).searchParams.get("nonce") ?? "";
  return { server, started, attempt, state: to(started).searchParams.get("state") };
}

describe("signing in", () => {
  it("goes to the provider and back to the page", async () => {
    const { server, started, attempt, state } = await begin();
    const asked = to(started).searchParams;
    expect(to(started).href).toContain(`${ISSUER}/auth?`);
    expect(asked.get("redirect_uri")).toBe(`${ORIGIN}/auth/callback`);
    expect(asked.get("code_challenge_method")).toBe("S256");

    const done = await server.callback(
      at(`/auth/callback?code=c&state=${state}`, attempt),
    );

    expect(to(done).href).toBe(`${ORIGIN}/investigations`);
    expect(grant.get("code_verifier")).toBeTruthy();
    expect(cookieOf(done, "sign-in")).toBe("");
    expect(done.headers.getSetCookie().join()).toMatch(
      /session=.*HttpOnly; SameSite=lax/i,
    );
    expect(await server.readSession(cookieOf(done, "session"))).toEqual({
      name: "Ann Otieno",
    });
  });

  it("names people by what the provider knows", async () => {
    for (const [claims, name] of [
      [{ preferred_username: "ann" }, "ann"],
      [{}, "user-1"],
    ] as const) {
      provider.claims = claims;
      const { server, attempt, state } = await begin();
      const done = await server.callback(
        at(`/auth/callback?code=c&state=${state}`, attempt),
      );
      expect(await server.readSession(cookieOf(done, "session"))).toEqual({ name });
    }
  });

  it.each(["https://evil.test", "//evil.test", "/\\evil.test", "javascript:alert(1)"])(
    "never returns to %s",
    async (next) => {
      const { server, attempt, state } = await begin(next);
      const done = await server.callback(
        at(`/auth/callback?code=c&state=${state}`, attempt),
      );
      expect(to(done).href).toBe(`${ORIGIN}/`);
    },
  );

  it("refuses answers that aren't to this attempt", async () => {
    const { server, attempt, state } = await begin();
    const failed = async (path: string, cookie: string) => {
      const response = await server.callback(at(path, cookie));
      expect(to(response).href).toBe(`${ORIGIN}/sign-in?problem=failed`);
      expect(cookieOf(response, "session")).toBeUndefined();
    };
    await failed("/auth/callback?code=c&state=other", attempt);
    await failed(`/auth/callback?code=c&state=${state}`, "");
    await failed(`/auth/callback?error=access_denied&state=${state}`, attempt);
    provider.nonce = "another";
    await failed(`/auth/callback?code=c&state=${state}`, attempt);
  });

  it("says when the provider is down, and asks it again next time", async () => {
    const server = await serverWith(SIGN_IN);
    provider.down = true;
    expect(to(await server.login(at("/auth/login"))).search).toBe(
      "?problem=unavailable",
    );
    provider.down = false;
    expect(to(await server.login(at("/auth/login"))).origin).toBe(ISSUER);
  });

  it("isn't there when sign-in is off", async () => {
    const server = await serverWith({ ENV: "development", API_KEY: "k" });
    const post = new Request(`${ORIGIN}/auth/logout`, {
      method: "POST",
      headers: { origin: ORIGIN, host: "app.test" },
    });
    for (const response of [
      await server.login(at("/auth/login")),
      await server.callback(at("/auth/callback")),
      await server.logout(post),
    ]) {
      expect(to(response).href).toBe(`${ORIGIN}/`);
    }
  });
});

describe("signing out", () => {
  const post = (origin: string) =>
    new Request(`${ORIGIN}/auth/logout`, { method: "POST", headers: { origin } });

  it("ends the session here and at the provider", async () => {
    const { logout } = await serverWith(SIGN_IN);
    const response = await logout(post(ORIGIN));
    expect(to(response).pathname).toBe("/logout");
    expect(to(response).searchParams.get("post_logout_redirect_uri")).toBe(
      `${ORIGIN}/sign-in`,
    );
    expect(cookieOf(response, "session")).toBe("");
  });

  it("works without the provider's help", async () => {
    provider.logout = false;
    expect(to(await (await serverWith(SIGN_IN)).logout(post(ORIGIN))).href).toBe(
      `${ORIGIN}/sign-in`,
    );
    provider.down = true;
    expect(to(await (await serverWith(SIGN_IN)).logout(post(ORIGIN))).href).toBe(
      `${ORIGIN}/sign-in`,
    );
  });

  it("can't be done by another site", async () => {
    const { logout } = await serverWith(SIGN_IN);
    expect((await logout(post("https://elsewhere.test"))).status).toBe(403);
  });
});

describe("cookies", () => {
  it("are bound to the host and https in a deployment", async () => {
    const server = await serverWith({
      ...SIGN_IN,
      ENV: "production",
      WEB_BASE_URL: "https://app.test",
      OIDC_ISSUER: "https://id.test",
    });
    expect(server.sessionCookie()).toBe("__Host-session");
    expect(server.cookieOptions(5)).toMatchObject({
      httpOnly: true,
      secure: true,
      path: "/",
      maxAge: 5,
    });
  });
});

describe("proxy", () => {
  it("sends people without a session to sign in, and back", async () => {
    const { proxy, sealSession } = await serverWith(SIGN_IN);
    const sent = await proxy(at("/investigations?objective=a%20b"));
    expect(to(sent).pathname).toBe("/sign-in");
    expect(to(sent).searchParams.get("next")).toBe("/investigations?objective=a%20b");
    expect((await proxy(at("/sign-in"))).headers.get("location")).toBeNull();
    const session = await sealSession({ name: "Ann" });
    expect((await proxy(at("/", `session=${session}`))).status).toBe(200);
  });

  it("allows only the page's own scripts", async () => {
    const { proxy } = await serverWith(SIGN_IN);
    const policies = [await proxy(at("/sign-in")), await proxy(at("/sign-in"))].map(
      (r) => r.headers.get("content-security-policy")!,
    );
    expect(policies[0]).not.toBe(policies[1]);
    expect(policies[0]).not.toContain("unsafe-eval");
    expect(policies[0]).not.toContain("unsafe-inline");
    expect(policies[0]).toContain("default-src 'none'");
    expect(policies[0]).toContain(`form-action 'self' ${ISSUER}`);
  });
});
