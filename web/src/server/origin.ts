import "server-only";
import { getConfig } from "@/server/config";

/**
 * Whether a state-changing request came from this app's own pages. Browsers
 * send Origin on every POST, so one without it isn't a page's.
 */
export function fromThisApp(request: Request): boolean {
  const origin = request.headers.get("origin");
  if (origin === null || !URL.canParse(origin)) return false;
  const { baseUrl } = getConfig();
  return baseUrl
    ? origin === baseUrl.origin
    : new URL(origin).host === request.headers.get("host");
}
