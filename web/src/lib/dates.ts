/** Dates and times in UTC, as the API counts them. */

export const today = () => new Date().toISOString().slice(0, 10);

/** 2025-12-31 -> 31 Dec 2025 */
export function dayText(iso: string): string {
  return new Date(`${iso.slice(0, 10)}T00:00:00Z`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

export function timeText(iso: string): string {
  return `${dayText(iso)}, ${iso.slice(11, 16)} UTC`;
}
