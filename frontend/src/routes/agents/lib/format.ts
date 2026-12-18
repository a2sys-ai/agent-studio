import i18n from '@/i18n'
import { asUtcDate } from '@/lib/date'

export function compact(n: number): string {
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}k`
  return String(Math.round(n))
}

export function usd(v: number): string {
  return `$${v.toFixed(v < 1 ? 3 : 2)}`
}

export function usd2(v: number): string {
  return `$${v.toFixed(2)}`
}

export function seconds(s: number): string {
  if (s < 60) return `${s.toFixed(1)}s`
  const t = Math.round(s)
  return `${Math.floor(t / 60)}m ${String(t % 60).padStart(2, '0')}s`
}

export function ago(iso: string, now: number = Date.now()): string {
  const minutes = Math.floor((now - asUtcDate(iso).getTime()) / 60_000)
  if (minutes < 1) return i18n.t('common.relativeTime.justNow')
  if (minutes < 60) return i18n.t('common.relativeTime.minutesAgo', { count: minutes })
  if (minutes < 1440)
    return i18n.t('common.relativeTime.hoursAgo', { count: Math.floor(minutes / 60) })
  return i18n.t('common.relativeTime.daysAgo', { count: Math.floor(minutes / 1440) })
}

export function percent(x: number): string {
  return `${(x * 100).toFixed(1)}%`
}
