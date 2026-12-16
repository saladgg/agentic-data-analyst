import { vi } from "vitest";

export const ORIGIN = "http://app.test";
export const RUN_ID = "5d1e7ce6-c665-410e-90f9-3ad48591f452";

export const SIGN_IN = {
  ENV: "development",
  API_KEY: "the-api-key",
  API_BASE_URL: "http://api.test",
  WEB_BASE_URL: ORIGIN,
  OIDC_ISSUER: "http://id.test",
  OIDC_CLIENT_ID: "web",
  OIDC_CLIENT_SECRET: "client-secret",
  SESSION_SECRET: "a-session-secret-of-32-characters",
};

/** The server modules anew, as a server started with this environment. */
export async function serverWith(env: Record<string, string>) {
  vi.resetModules();
  vi.unstubAllEnvs();
  for (const name of Object.keys(SIGN_IN)) vi.stubEnv(name, env[name]);
  return {
    ...(await import("@/server/session")),
    ...(await import("@/server/forward")),
    api: await import("@/app/api/v1/[...path]/route"),
    login: (await import("@/app/auth/login/route")).GET,
    callback: (await import("@/app/auth/callback/route")).GET,
    logout: (await import("@/app/auth/logout/route")).POST,
    proxy: (await import("@/proxy")).proxy,
  };
}

/** The value a response sets a cookie to. */
export function cookieOf(response: Response, name: string): string | undefined {
  const line = response.headers.getSetCookie().find((c) => c.startsWith(`${name}=`));
  return line?.slice(name.length + 1).split(";")[0];
}
