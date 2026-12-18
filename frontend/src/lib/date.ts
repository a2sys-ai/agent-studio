/**
 * Parse a server timestamp into a Date.
 * The server writes naive UTC, which browsers would read as local time, so UTC is forced.
 */
export function asUtcDate(timestamp: string): Date {
  const iso = /(?:Z|[+-]\d{2}:\d{2})$/.test(timestamp) ? timestamp : `${timestamp}Z`
  return new Date(iso)
}

/**
 * Server timestamp as the viewer's local date (YYYY-MM-DD).
 * Cutting the UTC date would show an entry made before 9 a.m. in UTC+9 on the previous day.
 */
export function localDate(timestamp: string): string {
  const date = asUtcDate(timestamp)
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${date.getFullYear()}-${month}-${day}`
}
