export function formatDuration(totalSeconds) {
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  return [hours, minutes, seconds].map((n) => String(n).padStart(2, "0")).join(":");
}

export const formatKm = (metres) => (metres == null ? "-" : `${(metres / 1000).toFixed(1)} km`);

export const round = (value, digits) => (value == null ? null : Number(value.toFixed(digits)));

// ISO date strings are shifted in UTC so the local timezone never changes the day.
export function addDays(isoDate, days) {
  const date = new Date(`${isoDate}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

// Monday = 0, matching the Python weekday numbering.
export const weekday = (isoDate) => (new Date(`${isoDate}T00:00:00Z`).getUTCDay() + 6) % 7;

export const activityLabel = (activity) =>
  `${activity.start_time.slice(0, 10)} ${activity.strength_type ?? activity.sport_type} ` +
  `(${Math.floor(activity.duration_seconds / 60)} min)`;
