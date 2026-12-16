import { type NextRequest, NextResponse } from "next/server";
import { getConfig } from "@/server/config";
import { readSession, sessionCookie } from "@/server/session";

/**
 * For pages: the Content-Security-Policy, and a redirect to sign in. This
 * is a convenience, not the guard: the API routes check the session
 * themselves (server/forward.ts), and pages hold no data.
 */
export async function proxy(request: NextRequest): Promise<Response> {
  const { pathname, search } = request.nextUrl;
  const { oidc, baseUrl } = getConfig();
  if (pathname !== "/sign-in") {
    const session = await readSession(request.cookies.get(sessionCookie())?.value);
    if (session === null) {
      const signIn = new URL("/sign-in", baseUrl ?? request.url);
      signIn.searchParams.set("next", pathname + search);
      return NextResponse.redirect(signIn);
    }
  }

  const nonce = Buffer.from(crypto.randomUUID()).toString("base64");
  const dev = process.env.NODE_ENV === "development";
  const csp = [
    "default-src 'none'",
    // Charts run on Vega's interpreter, so nothing needs eval. Next's dev
    // server does.
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    `style-src 'self' ${dev ? "'unsafe-inline'" : `'nonce-${nonce}'`}`,
    "font-src 'self'",
    "img-src 'self' data:",
    "connect-src 'self'",
    // Signing out redirects to the provider.
    `form-action 'self'${oidc ? ` ${oidc.issuer.origin}` : ""}`,
    "base-uri 'none'",
    "frame-ancestors 'none'",
  ].join("; ");

  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("content-security-policy", csp);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("content-security-policy", csp);
  response.headers.set("referrer-policy", "same-origin");
  response.headers.set("x-content-type-options", "nosniff");
  return response;
}

export const config = {
  matcher: ["/((?!api/|auth/|healthz$|_next/static/|icon.svg$).*)"],
};
