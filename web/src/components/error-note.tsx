import { ApiError } from "@/lib/api";

/** What went wrong, with what support needs to find it in the logs. */
export function ErrorNote({ error }: { error: Error }) {
  const requestId = error instanceof ApiError ? error.requestId : undefined;
  return (
    <div role="alert" className="border-l-4 border-bad bg-mist px-4 py-3">
      <p className="font-medium">{error.message}</p>
      {requestId && (
        <p className="mt-1 text-sm break-all text-muted">Request id: {requestId}</p>
      )}
    </div>
  );
}
