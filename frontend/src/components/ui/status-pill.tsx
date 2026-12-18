import * as React from 'react'
import { cva, type VariantProps } from 'class-variance-authority'

import { cn } from '@/lib/utils'

// Status reads from surface color and text, without a
// dot. Only running shows a ring filled by progress.
const statusPillVariants = cva(
  'inline-flex h-5 items-center gap-1.5 rounded-full px-[5px] text-xs font-semibold tracking-wide whitespace-nowrap',
  {
    variants: {
      tone: {
        good: 'bg-good-weak text-good',
        crit: 'bg-crit-weak text-crit',
        warn: 'bg-warn-weak text-warn',
        primary: 'bg-primary-weak text-primary',
        muted: 'bg-input/50 text-muted-foreground',
      },
    },
    defaultVariants: { tone: 'muted' },
  },
)

function StatusPill({
  className,
  tone,
  ...props
}: React.ComponentProps<'span'> & VariantProps<typeof statusPillVariants>) {
  return (
    <span
      data-slot="status-pill"
      data-tone={tone}
      className={cn(statusPillVariants({ tone }), className)}
      {...props}
    />
  )
}

function ProgressRing({
  value,
  max,
  className,
}: {
  value: number
  max: number
  className?: string
}) {
  const pct = max > 0 ? Math.round((Math.min(value, max) * 100) / max) : 0
  return (
    <svg
      data-slot="progress-ring"
      viewBox="0 0 16 16"
      fill="none"
      aria-hidden="true"
      className={cn('size-3 shrink-0 -rotate-90', className)}
    >
      <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeOpacity={0.25} strokeWidth={2.5} />
      <circle
        cx="8"
        cy="8"
        r="5.5"
        stroke="currentColor"
        strokeWidth={2.5}
        pathLength={100}
        strokeDasharray={`${pct} 100`}
        className="transition-[stroke-dasharray] duration-500"
      />
    </svg>
  )
}

function RunningPill({
  done,
  total,
  label = 'running',
  className,
}: {
  done: number
  total: number
  label?: string
  className?: string
}) {
  return (
    <StatusPill
      tone="primary"
      title={`Task ${done}/${total}`}
      aria-label={`${label}, Task ${done}/${total}`}
      className={className}
    >
      <ProgressRing value={done} max={total} />
      {label}
    </StatusPill>
  )
}

export { StatusPill, RunningPill, ProgressRing, statusPillVariants }
