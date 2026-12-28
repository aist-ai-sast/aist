import { formatDistanceStrict } from "date-fns";

const DATE_ONLY_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const HAS_TIME_PATTERN = /[tT]\d{2}:\d{2}/;

/** How long ago a past moment was, as "3 days ago"; a clock running behind the server's reads it as now. */
export function formatAge(value?: string | null): string | null {
  if (!value) return null;
  const time = new Date(value).getTime();
  if (Number.isNaN(time)) return null;
  const now = Date.now();
  return formatDistanceStrict(Math.min(time, now), now, { addSuffix: true });
}

export function formatDateForUI(value?: string | null): string | null {
  if (!value) return null;

  const normalized = value.trim();
  if (!normalized) return null;

  if (DATE_ONLY_PATTERN.test(normalized)) {
    return normalized;
  }

  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) {
    return normalized;
  }

  if (!HAS_TIME_PATTERN.test(normalized)) {
    return date.toLocaleDateString();
  }

  return date.toLocaleString();
}

export function formatDurationFromSeconds(durationSeconds?: number) {
  if (durationSeconds == null || durationSeconds < 0) return null;
  if (durationSeconds < 60) return `${durationSeconds} sec`;
  const totalMinutes = Math.floor(durationSeconds / 60);
  if (totalMinutes < 60) return `${totalMinutes} min`;
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (!minutes) return `${hours} h`;
  return `${hours} h ${minutes} min`;
}
