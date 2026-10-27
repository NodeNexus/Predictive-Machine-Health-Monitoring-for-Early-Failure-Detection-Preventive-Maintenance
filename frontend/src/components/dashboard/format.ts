import { isApiError } from "../../services/api";

export type Tone = "ok" | "warn" | "bad" | "neutral" | "info";

export function errorMessage(error: unknown) {
  if (isApiError(error)) return error.detail ?? error.message;
  return error instanceof Error ? error.message : "The backend could not be reached.";
}

export const capitalise = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/** The backend serializes UTC times without a zone marker; treat those as UTC. */
export function parseUtc(value: string): number {
  return Date.parse(/(Z|[+-]\d\d:?\d\d)$/.test(value) ? value : `${value}Z`);
}

export function formatDuration(ms: number) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mmss = `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return h > 0 ? `${h}:${mmss}` : mmss;
}

export function healthTone(status: string): Tone {
  return status === "normal" ? "ok" : status === "warning" ? "warn" : status === "critical" ? "bad" : "neutral";
}
