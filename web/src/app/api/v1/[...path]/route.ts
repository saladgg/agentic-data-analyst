import type { NextRequest } from "next/server";
import { forward } from "@/server/forward";
import { sessionCookie } from "@/server/session";

async function handle(
  request: NextRequest,
  { params }: RouteContext<"/api/v1/[...path]">,
): Promise<Response> {
  const { path } = await params;
  return forward(request, path.join("/"), request.cookies.get(sessionCookie())?.value);
}

export { handle as GET, handle as POST };
