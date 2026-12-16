import { NextResponse } from "next/server";
import { getConfig } from "@/server/config";
import { signOutUrl } from "@/server/oidc";
import { fromThisApp } from "@/server/origin";
import { cookieOptions, sessionCookie } from "@/server/session";

export async function POST(request: Request): Promise<Response> {
  if (!fromThisApp(request)) return new Response("Forbidden", { status: 403 });
  const { baseUrl, oidc } = getConfig();
  if (oidc === null) return NextResponse.redirect(new URL("/", request.url), 303);
  const target = await signOutUrl().catch(() => new URL("/sign-in", baseUrl!));
  const response = NextResponse.redirect(target, 303);
  response.cookies.set(sessionCookie(), "", cookieOptions(0));
  return response;
}
