import { type NextRequest, NextResponse } from "next/server";
import { getConfig } from "@/server/config";
import { finishSignIn } from "@/server/oidc";
import {
  attemptCookie,
  cookieOptions,
  readAttempt,
  sealSession,
  sessionCookie,
} from "@/server/session";

export async function GET(request: NextRequest): Promise<Response> {
  const { baseUrl, oidc, sessionSeconds } = getConfig();
  if (oidc === null) return NextResponse.redirect(new URL("/", request.url));
  const attempt = await readAttempt(request.cookies.get(attemptCookie())?.value);
  let response: NextResponse;
  try {
    if (attempt === null) throw new Error("No sign-in was started here.");
    const name = await finishSignIn(request.nextUrl.search, attempt);
    response = NextResponse.redirect(new URL(attempt.next, baseUrl!));
    response.cookies.set(
      sessionCookie(),
      await sealSession({ name }),
      cookieOptions(sessionSeconds),
    );
  } catch (error) {
    console.error("Sign-in failed", error);
    response = NextResponse.redirect(new URL("/sign-in?problem=failed", baseUrl!));
  }
  // Each attempt is good for one answer.
  response.cookies.set(attemptCookie(), "", cookieOptions(0));
  return response;
}
