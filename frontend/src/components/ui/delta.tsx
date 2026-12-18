import * as React from 'react'

import { cn } from '@/lib/utils'

// format receives the magnitude only; the sign is always shown and zero is ±0.
function Delta({
  value,
  format = String,
  better = 'higher',
  verdict,
  inconclusive = false,
  className,
}: {
  value: number
  format?: (magnitude: number) => string
  better?: 'higher' | 'lower'
  verdict?: React.ReactNode
  inconclusive?: boolean
  className?: string
}) {
  const sign = value > 0 ? '+' : value < 0 ? '−' : '±'
  const improved = better === 'higher' ? value > 0 : value < 0
  const tone =
    value === 0
      ? 'muted'
      : inconclusive
        ? 'neutral'
        : improved
          ? 'good'
          : 'warn'
  return (
    <span
      data-slot="delta"
      data-tone={tone}
      className={cn(
        'font-mono text-xs tabular-nums',
        {
          muted: 'text-muted-foreground',
          neutral: 'text-foreground',
          good: 'text-good',
          warn: 'text-warn',
        }[tone],
        className,
      )}
    >
      {sign}
      {format(Math.abs(value))}
      {verdict && (
        <span className={cn('ml-1 font-sans', tone === 'neutral' && 'text-muted-foreground')}>
          {verdict}
        </span>
      )}
    </span>
  )
}

export { Delta }
