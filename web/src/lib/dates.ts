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

/** How long until then: "3 h 59 min"; null once it has passed. */
export function timeLeft(iso: string, now: number): string | null {
  const minutes = Math.ceil((Date.parse(iso) - now) / 60_000);
  if (minutes <= 0) return null;
  const hours = Math.floor(minutes / 60);
  const rest = `${minutes % 60} min`;
  return hours > 0 ? `${hours} h ${rest}` : rest;
}

export function timeText(iso: string): string {
  return `${dayText(iso)}, ${iso.slice(11, 16)} UTC`;
}
