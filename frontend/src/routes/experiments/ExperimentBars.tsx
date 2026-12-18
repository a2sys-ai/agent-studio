import { Link } from 'react-router'

import { ProgressRing, StatusPill } from '@/components/ui/status-pill'
import { cn } from '@/lib/utils'
import { STATUS_ORDER, type RepeatStatus, type StatusCounts } from '@/routes/experiments/stats'

const STATUS_TONE = {
  completed: 'good',
  running: 'primary',
  queued: 'warn',
  failed: 'crit',
  stopped: 'muted',
} as const

export function RepeatPill({
  status,
  label,
  progress,
}: {
  status: RepeatStatus
  label?: string
  progress?: number
}) {
  const ring = status === 'running' && progress !== undefined
  return (
    <StatusPill
      tone={STATUS_TONE[status]}
      title={progress === undefined ? undefined : `${Math.round(progress * 100)}%`}
    >
      {ring && <ProgressRing value={Math.round(progress * 100)} max={100} />}
      {label ?? status}
    </StatusPill>
  )
}

const STATUS_FILL: Record<RepeatStatus, string> = {
  completed: 'bg-good',
  running: 'bg-primary',
  queued: 'bg-warn',
  failed: 'bg-crit',
  stopped: 'bg-subtle',
}

/**
 * Status share bar of a repeat; `scale` (0 to 1) sets its length relative to other rows.
 */
export function StatusStack({
  counts,
  scale,
  width = 120,
  label: named,
  className,
}: {
  counts: StatusCounts
  scale: number
  width?: number
  /** Label read instead of the per-status counts. */
  label?: string
  className?: string
}) {
  const parts = STATUS_ORDER.filter((status) => counts[status] > 0)
  if (parts.length === 0) return null
  const label = named ?? parts.map((status) => `${counts[status]} ${status}`).join(', ')
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={cn(
        'inline-flex h-1.5 overflow-hidden rounded-full bg-panel-3 align-middle',
        className,
      )}
      style={{ width: Math.max(10, Math.round(width * Math.min(1, scale))) }}
    >
      {parts.map((status) => (
        <i
          key={status}
          className={cn('block h-full', STATUS_FILL[status])}
          style={{ flex: counts[status] }}
        />
      ))}
    </span>
  )
}

export function Meter({
  value,
  tone = 'primary',
  fill: fillClass,
  width = 72,
}: {
  value: number
  tone?: 'primary' | 'good' | 'subtle' | 'warn'
  /** Fill color class, for colors outside `tone` such as the three bands of a continuous score. */
  fill?: string
  width?: number
}) {
  const fill =
    fillClass ??
    { primary: 'bg-primary', good: 'bg-good', subtle: 'bg-subtle', warn: 'bg-warn' }[tone]
  return (
    <span
      className="relative inline-block h-1.5 rounded-full bg-panel-3 align-middle"
      style={{ width }}
      aria-hidden
    >
      <i
        className={cn('absolute inset-y-0 left-0 rounded-full', fill)}
        style={{ width: `${(Math.max(0, Math.min(1, value)) * 100).toFixed(1)}%` }}
      />
    </span>
  )
}

/**
 * One bar row: name, bar and value. `sd` overlays a ± standard
 * deviation band; `mine` colors it as the user's agent.
 */
export function BarRow({
  label,
  sub,
  value,
  sd,
  text,
  tone = 'primary',
  mine = false,
  to,
}: {
  label: string
  sub?: string
  value: number
  sd?: number
  text?: string
  tone?: 'primary' | 'subtle'
  mine?: boolean
  to?: string
}) {
  const v = Math.max(0, Math.min(1, value))
  const body = (
    <>
      <span
        className={cn(
          'min-w-0 truncate text-[13px]',
          mine && 'font-semibold text-primary',
          to && 'group-hover/bar:text-primary',
        )}
        title={sub ? `${label} ${sub}` : label}
      >
        {label}
        {sub && <small className="ml-1 text-xs font-normal text-muted-foreground">{sub}</small>}
      </span>
      <span className="relative h-1.5 rounded-full bg-muted">
        <i
          className={cn(
            'absolute inset-y-0 left-0 rounded-full',
            tone === 'subtle' ? 'bg-subtle' : 'bg-chart-1',
          )}
          style={{ width: `${(v * 100).toFixed(1)}%` }}
        />
        {sd ? (
          <em
            className="absolute inset-y-0 rounded-full bg-foreground opacity-[.18]"
            style={{
              left: `${(Math.max(0, value - sd) * 100).toFixed(1)}%`,
              width: `${((Math.min(1, value + sd) - Math.max(0, value - sd)) * 100).toFixed(1)}%`,
            }}
          />
        ) : null}
      </span>
      <span className="text-right font-mono text-xs whitespace-nowrap tabular-nums">
        {text ?? `${Math.round(v * 100)}%`}
      </span>
    </>
  )
  const row = cn(
    'group/bar grid grid-cols-[minmax(0,1.1fr)_2fr_40px] items-center gap-2.5 py-[5px] text-inherit no-underline',
    mine && '-mx-1.5 rounded-md bg-primary-weak px-1.5',
  )
  return to ? (
    <Link to={to} className={row}>
      {body}
    </Link>
  ) : (
    <div className={row}>{body}</div>
  )
}
