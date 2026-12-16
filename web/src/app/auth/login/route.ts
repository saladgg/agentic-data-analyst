import { type NextRequest, NextResponse } from "next/server";
import { getConfig } from "@/server/config";
import { startSignIn } from "@/server/oidc";
import {
  ATTEMPT_SECONDS,
  attemptCookie,
  cookieOptions,
  localPath,
  sealAttempt,
} from "@/server/session";

export async function GET(request: NextRequest): Promise<Response> {
  const { baseUrl, oidc } = getConfig();
  if (oidc === null) return NextResponse.redirect(new URL("/", request.url));
  try {
    const next = localPath(request.nextUrl.searchParams.get("next"));
    const { url, attempt } = await startSignIn(next);
    const response = NextResponse.redirect(url);
    response.cookies.set(
      attemptCookie(),
      await sealAttempt(attempt),
      cookieOptions(ATTEMPT_SECONDS),
    );
    return response;
  } catch (error) {
    console.error("Couldn't start signing in", error);
    return NextResponse.redirect(new URL("/sign-in?problem=unavailable", baseUrl!));
  }
}
