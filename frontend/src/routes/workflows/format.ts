import i18n from '@/i18n'
import { asUtcDate, localDate } from '@/lib/date'

const parse = (iso: string) => asUtcDate(iso).getTime()

export function relative(iso: string, now = Date.now()): string {
  const m = Math.round((now - parse(iso)) / 60_000)
  if (m < 1) return 'just now'
  if (m < 60) return `${m}m ago`
  const h = Math.round(m / 60)
  if (h < 24) return `${h}h ago`
  return `${Math.round(h / 24)}d ago`
}

export function hms(seconds: number | null | undefined): string {
  if (seconds == null) return '—'
  const s = Math.max(0, Math.round(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  if (h) return `${h}h ${m}m`
  if (m) return `${m}m ${s % 60}s`
  return `${s % 60}s`
}

export const elapsedSeconds = (iso: string, now = Date.now()) => (now - parse(iso)) / 1000

export const shortId = (id: string) => id.slice(0, 8)
export const stamp = (iso: string | null) => (iso ? localDate(iso) : '—')
export const dottedDate = (iso: string) => localDate(iso).replaceAll('-', '.')
export function monthDayTime(iso: string | null): string {
  if (!iso) return '—'
  const d = asUtcDate(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}
export const money = (usd: number | null | undefined) =>
  usd == null ? null : `$${usd.toFixed(usd < 1 ? 4 : 2)}`

export const loadFailure = (error: Error | null) =>
  error
    ? i18n.t('common.loadFailure.withReason', { reason: error.message })
    : i18n.t('common.loadFailure.message')
