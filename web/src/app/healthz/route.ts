/** Liveness only: says nothing about the API. */
export const dynamic = "force-dynamic";

export function GET(): Response {
  return new Response("ok");
}
