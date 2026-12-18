import { Check, Circle, Ellipsis, Minus, X } from 'lucide-react'
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import { StatusPill } from '@/components/ui/status-pill'
import { cn } from '@/lib/utils'
import type { ProblemState } from '@/routes/runs/problem/state'
import { SCORE_PILL, SCORE_STATUS_TONE, type ScoreTone } from '@/routes/runs/scoring'

/**
 * One Statistic cell: `StatisticItem` (`components/ui/statistic.tsx`) plus an `extra` bar slot.
 */
export function StatItem({
  label,
  value,
  sub,
  extra,
}: {
  label: ReactNode
  value: ReactNode
  sub?: ReactNode
  extra?: ReactNode
}) {
  return (
    <div data-slot="statistic-item" className="min-w-0 border-t border-l px-5 py-4">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-1 font-mono text-lg tabular-nums">{value}</dd>
      {sub != null && <dd className="text-xs text-muted-foreground">{sub}</dd>}
      {extra && <dd className="mt-2">{extra}</dd>}
    </div>
  )
}

/** Pass and fail shares as one bar; the remainder is the unscored share. */
export function ShareBar({ good, bad }: { good: number; bad: number }) {
  return (
    <span aria-hidden className="flex h-1 overflow-hidden rounded-full bg-panel-3">
      <i className="bg-good" style={{ width: `${good * 100}%` }} />
      <i className="bg-crit" style={{ width: `${bad * 100}%` }} />
    </span>
  )
}

/**
 * Value bar with a tick at the repeat's median; above
 * 1.5 times the median it turns to the warning color.
 */
export function MedianMeter({
  value,
  median,
  format,
}: {
  value: number
  median: number
  format: (value: number) => string
}) {
  const { t } = useTranslation()
  const max = Math.max(value, median, 1e-9) * 1.15
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <span
        aria-hidden
        className="relative inline-block h-1.5 w-full max-w-[150px] rounded-full bg-panel-3"
      >
        <i
          className={cn(
            'absolute inset-y-0 left-0 rounded-full',
            value > median * 1.5 ? 'bg-warn' : 'bg-primary',
          )}
          style={{ width: `${((value / max) * 100).toFixed(1)}%` }}
        />
        <b
          className="absolute -top-[3px] -bottom-[3px] w-0.5 rounded-[1px] bg-foreground opacity-55"
          style={{ left: `${((median / max) * 100).toFixed(1)}%` }}
        />
      </span>
      <span>{t('runs.medianMeter.median', { value: format(median) })}</span>
    </div>
  )
}

const MARK_TONE: Record<ProblemState, string> = {
  resolved: 'bg-good-weak text-good',
  failed: 'bg-crit-weak text-crit',
  // `tone` sets the actual color; this applies only without one.
  scored: 'bg-panel-3 text-subtle',
  stopped: 'bg-panel-3 text-subtle',
  running: 'bg-primary-weak text-primary',
  queued: 'border border-dashed border-input bg-panel-3 text-subtle',
  notrun: 'border border-dashed bg-panel-3 text-subtle',
}

/** Result cell, drawn with icons instead of text symbols. */
export function ResultMark({
  state,
  tone = null,
  text,
  on = false,
}: {
  state: ProblemState | null
  /** Three-band color of a `scored` cell. */
  tone?: ScoreTone | null
  /** Short reward value written in a `scored` cell; a dot is drawn without it. */
  text?: string
  on?: boolean
}) {
  const icon =
    state === 'resolved' ? (
      <Check strokeWidth={2.5} className="size-3.5" />
    ) : state === 'failed' ? (
      <X strokeWidth={2.5} className="size-3.5" />
    ) : state === 'stopped' ? (
      <svg viewBox="0 0 24 24" aria-hidden className="size-3.5">
        <rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor" />
      </svg>
    ) : state === 'running' ? (
      <Ellipsis strokeWidth={2.5} className="size-3.5" />
    ) : state === 'notrun' ? (
      <Minus strokeWidth={2.5} className="size-3.5" />
    ) : state === 'scored' ? (
      text ? (
        <span className="px-1 font-mono text-[11px] font-semibold tabular-nums">{text}</span>
      ) : (
        <Circle strokeWidth={0} fill="currentColor" className="size-2.5" />
      )
    ) : (
      <Circle className="size-2 text-muted-foreground" />
    )
  return (
    <span
      aria-hidden
      className={cn(
        'inline-grid h-[22px] min-w-[22px] place-items-center rounded-[5px]',
        tone ? SCORE_PILL[tone] : state ? MARK_TONE[state] : 'bg-panel-3',
        on && 'outline-2 outline-offset-1 outline-foreground',
      )}
    >
      {icon}
    </span>
  )
}

const PILL_TONE: Record<ProblemState, 'good' | 'crit' | 'primary' | 'warn' | 'muted'> = {
  resolved: 'good',
  failed: 'crit',
  scored: 'muted',
  running: 'primary',
  stopped: 'muted',
  queued: 'warn',
  notrun: 'muted',
}

/**
 * Problem status pill. For runs not scored by pass rate,
 * `label` is the reward and `tone` picks one of three colors.
 */
export function ProblemPill({
  state,
  label,
  tone = null,
}: {
  state: ProblemState
  label: string
  tone?: ScoreTone | null
}) {
  return <StatusPill tone={tone ? SCORE_STATUS_TONE[tone] : PILL_TONE[state]}>{label}</StatusPill>
}
