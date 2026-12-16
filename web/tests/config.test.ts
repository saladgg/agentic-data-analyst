// @vitest-environment node
import { describe, expect, it } from "vitest";
import { readConfig } from "@/server/config";

export const DEPLOYED = {
  API_KEY: "k",
  API_BASE_URL: "http://api:8000/",
  WEB_BASE_URL: "https://analyst.example",
  OIDC_ISSUER: "https://id.example/realms/main",
  OIDC_CLIENT_ID: "web",
  OIDC_CLIENT_SECRET: "s",
  SESSION_SECRET: "x".repeat(32),
};

describe("readConfig", () => {
  it("reads a deployment", () => {
    const config = readConfig(DEPLOYED);
    expect(config.apiBaseUrl).toBe("http://api:8000");
    expect(config.oidc?.clientId).toBe("web");
    expect(config.sessionSeconds).toBe(8 * 3600);
  });

  it("runs without sign-in in development only", () => {
    expect(readConfig({ ENV: "development", API_KEY: "k" }).oidc).toBeNull();
    for (const ENV of [undefined, "production", "staging", "Development"]) {
      expect(() => readConfig({ ENV, API_KEY: "k" })).toThrow(
        /Sign-in needs OIDC_ISSUER/,
      );
    }
  });

  it.each([
    [{ API_KEY: "" }, /API_KEY/],
    [{ API_BASE_URL: "file:///etc" }, /API_BASE_URL must be/],
    [{ API_BASE_URL: "nonsense" }, /API_BASE_URL must be/],
    [{ SESSION_HOURS: "0" }, /SESSION_HOURS/],
    [{ SESSION_HOURS: "48" }, /SESSION_HOURS/],
    [{ SESSION_HOURS: "long" }, /SESSION_HOURS/],
    [{ SESSION_SECRET: "short" }, /32 characters/],
    [{ OIDC_CLIENT_SECRET: "" }, /Sign-in needs OIDC_CLIENT_SECRET/],
    [
      { OIDC_CLIENT_SECRET: "", ENV: "development" },
      /Sign-in needs OIDC_CLIENT_SECRET/,
    ],
    [{ WEB_BASE_URL: "http://analyst.example" }, /must use https/],
    [{ OIDC_ISSUER: "http://id.example" }, /must use https/],
  ])("refuses %o", (change, message) => {
    expect(() => readConfig({ ...DEPLOYED, ...change })).toThrow(message);
  });
});
