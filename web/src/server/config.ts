import "server-only";

/**
 * Settings from the environment, read once. ENV means what it means to the
 * API: anything but "development" is treated as a deployment, where the app
 * refuses to start without sign-in (WEB-3): whoever can open it spends its
 * API key's budget.
 */

export interface OidcConfig {
  issuer: URL;
  clientId: string;
  clientSecret: string;
}

export interface Config {
  development: boolean;
  apiBaseUrl: string;
  apiKey: string;
  /** Where users reach the app; needed for sign-in redirects. */
  baseUrl: URL | null;
  /** Null: no sign-in (development only). */
  oidc: OidcConfig | null;
  sessionSecret: string;
  sessionSeconds: number;
}

export class ConfigError extends Error {}

const OIDC_SETTINGS = [
  "OIDC_ISSUER",
  "OIDC_CLIENT_ID",
  "OIDC_CLIENT_SECRET",
  "SESSION_SECRET",
  "WEB_BASE_URL",
] as const;

function url(name: string, value: string): URL {
  if (!URL.canParse(value) || !/^https?:$/.test(new URL(value).protocol)) {
    throw new ConfigError(`${name} must be an http(s) URL.`);
  }
  return new URL(value);
}

export function readConfig(env: Record<string, string | undefined>): Config {
  const development = env.ENV === "development";
  if (!env.API_KEY) {
    throw new ConfigError("Set API_KEY to a client key from the API's API_KEYS.");
  }
  const apiBaseUrl = url("API_BASE_URL", env.API_BASE_URL || "http://localhost:8000");
  const sessionHours = Number(env.SESSION_HOURS || "8");
  if (!(sessionHours > 0 && sessionHours <= 24)) {
    throw new ConfigError("SESSION_HOURS must be between 0 and 24.");
  }

  const missing = OIDC_SETTINGS.filter((name) => !env[name]);
  const wantsSignIn = Boolean(env.OIDC_ISSUER || env.OIDC_CLIENT_ID);
  if (missing.length > 0 && (wantsSignIn || !development)) {
    throw new ConfigError(
      `Sign-in needs ${missing.join(", ")}. Only ENV=development runs without it.`,
    );
  }

  const shared = {
    development,
    apiBaseUrl: apiBaseUrl.href.replace(/\/+$/, ""),
    apiKey: env.API_KEY,
    sessionSeconds: Math.round(sessionHours * 3600),
  };
  if (!wantsSignIn) {
    return { ...shared, baseUrl: null, oidc: null, sessionSecret: "" };
  }

  const issuer = url("OIDC_ISSUER", env.OIDC_ISSUER!);
  const baseUrl = url("WEB_BASE_URL", env.WEB_BASE_URL!);
  if (!development && [issuer, baseUrl].some((u) => u.protocol !== "https:")) {
    throw new ConfigError("OIDC_ISSUER and WEB_BASE_URL must use https.");
  }
  if (env.SESSION_SECRET!.length < 32) {
    throw new ConfigError("SESSION_SECRET must be at least 32 characters.");
  }
  return {
    ...shared,
    baseUrl,
    oidc: {
      issuer,
      clientId: env.OIDC_CLIENT_ID!,
      clientSecret: env.OIDC_CLIENT_SECRET!,
    },
    sessionSecret: env.SESSION_SECRET!,
  };
}

let config: Config | undefined;

export function getConfig(): Config {
  return (config ??= readConfig(process.env));
}
