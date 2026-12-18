import type { ComponentProps, ReactNode } from 'react'

import type { GroupCondition } from '@/api/queries/insights'
import type { ScoreConfig } from '@/api/queries/runs'
import { Delta } from '@/components/ui/delta'
import { StatusPill } from '@/components/ui/status-pill'
import { cn } from '@/lib/utils'
import { METRIC_TEXT, SUB } from '@/routes/experiments/compare/labels'
import { conditionBadgeOf, TRIAL_METRIC, type TrialMetric } from '@/routes/insights/compare/format'
import { formatScoreAmount } from '@/routes/runs/scoring'

export function H2({ title, small }: { title: string; small?: ReactNode }) {
  return (
    <h2 className="mt-5 mb-2 text-[15px] font-semibold">
      {title}{' '}
      {small !== undefined && (
        <span className="ml-1 text-xs font-normal text-muted-foreground">{small}</span>
      )}
    </h2>
  )
}

/** The server judges the axes. */
export function ConditionBadge({ condition }: { condition: GroupCondition }) {
  const badge = conditionBadgeOf(condition)
  return (
    <StatusPill tone={badge.tone} title={badge.hint}>
      {badge.label}
    </StatusPill>
  )
}

/** In the unit of `scoring` for continuous scores, otherwise in %p. */
export function PointsDelta({
  value,
  title,
  scoring = null,
}: {
  value: number
  title?: string
  scoring?: ScoreConfig | null
}) {
  return (
    <span title={title} className="ml-1">
      <Delta
        value={round(value)}
        format={(m) => (scoring ? formatScoreAmount(scoring, m) : `${(m * 100).toFixed(1)}%p`)}
      />
    </span>
  )
}

/** Metrics without a better direction, such as call counts, get no color. */
export function MetricDelta({
  metric,
  value,
  title,
}: {
  metric: TrialMetric
  value: number
  title?: string
}) {
  const { better } = TRIAL_METRIC[metric]
  const magnitude = METRIC_TEXT[metric].delta
  if (better === null)
    return (
      <span title={title} className="ml-1 font-mono text-xs text-muted-foreground tabular-nums">
        {round(value) === 0 ? '±' : value > 0 ? '+' : '−'}
        {magnitude(Math.abs(value))}
      </span>
    )
  return (
    <span title={title} className="ml-1">
      <Delta value={round(value)} format={magnitude} better={better} />
    </span>
  )
}

/** Keeps rounding error from showing 0 as −0.0. */
function round(value: number) {
  return Math.abs(value) < 1e-9 ? 0 : value
}

export function Muted({ className, ...props }: ComponentProps<'span'>) {
  return <span className={cn(SUB, className)} {...props} />
}
