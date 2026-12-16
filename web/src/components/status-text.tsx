import type { RunStatus } from "@/lib/api";
import { STATUS } from "@/lib/runs";

const COLOUR: Partial<Record<RunStatus, string>> = {
  completed: "text-good",
  failed: "text-bad",
  cancelled: "text-muted",
};

export function StatusText({ status }: { status: RunStatus }) {
  return (
    <span className={`font-medium ${COLOUR[status] ?? "text-ink"}`}>
      {STATUS[status]}
    </span>
  );
}
