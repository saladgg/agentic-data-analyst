import "server-only";
import { sealData, unsealData } from "iron-session";
import { getConfig } from "@/server/config";

/**
 * Who is signed in, in an encrypted HttpOnly cookie. There is no session
 * store, so a session can't be revoked before it expires (SESSION_HOURS).
 */

export interface Session {
  name: string;
}

/** What must survive the trip to the identity provider and back. */
export interface SignInAttempt {
  state: string;
  nonce: string;
  verifier: string;
  next: string;
}

export const ATTEMPT_SECONDS = 600;

function cookieName(base: string): string {
  // __Host-: https only, this host only, whole site.
  return getConfig().baseUrl?.protocol === "https:" ? `__Host-${base}` : base;
}

export const sessionCookie = () => cookieName("session");
export const attemptCookie = () => cookieName("sign-in");

export function cookieOptions(maxAge: number) {
  return {
    httpOnly: true,
    // Lax, not strict: the provider's redirect back is a cross-site visit.
    sameSite: "lax" as const,
    secure: getConfig().baseUrl?.protocol === "https:",
    path: "/",
    maxAge,
  };
}

// The kind is sealed in, so one cookie can't be replayed as the other.
type Kind = "session" | "attempt";

async function seal(kind: Kind, data: object, ttl: number): Promise<string> {
  return sealData({ kind, data }, { password: getConfig().sessionSecret, ttl });
}

async function unseal<T>(kind: Kind, value: string | undefined, ttl: number) {
  if (!value) return null;
  try {
    const sealed = await unsealData<{ kind?: Kind; data?: T }>(value, {
      password: getConfig().sessionSecret,
      ttl,
    });
    return sealed.kind === kind ? (sealed.data ?? null) : null;
  } catch {
    return null; // Not ours, or tampered with.
  }
}

export const sealSession = (session: Session) =>
  seal("session", session, getConfig().sessionSeconds);
export const sealAttempt = (attempt: SignInAttempt) =>
  seal("attempt", attempt, ATTEMPT_SECONDS);
export const readAttempt = (value: string | undefined) =>
  unseal<SignInAttempt>("attempt", value, ATTEMPT_SECONDS);

/** The session, or null when nobody is signed in (and sign-in is on). */
export async function readSession(value: string | undefined): Promise<Session | null> {
  if (getConfig().oidc === null) return { name: "" };
  return unseal<Session>("session", value, getConfig().sessionSeconds);
}

/** A path in this app to return to, whatever was asked for. */
export function localPath(next: string | null | undefined): string {
  // "//host" and "/\host" are other sites to a browser.
  return next && /^\/(?![/\\])[^\s\\]*$/.test(next) ? next : "/";
}
