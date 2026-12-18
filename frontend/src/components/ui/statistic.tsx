import * as React from 'react'

import { cn } from '@/lib/utils'

// Each cell draws top and left borders and the outer 1px is
// clipped, so lines stay between cells however it wraps.
function Statistic({ className, children, ...props }: React.ComponentProps<'dl'>) {
  return (
    <div data-slot="statistic" className={cn('overflow-hidden rounded-lg border bg-card', className)}>
      <dl className="-mt-px -ml-px grid grid-cols-[repeat(auto-fit,minmax(9rem,1fr))]" {...props}>
        {children}
      </dl>
    </div>
  )
}

function StatisticItem({
  label,
  value,
  sub,
  className,
}: {
  label: React.ReactNode
  value: React.ReactNode
  sub?: React.ReactNode
  className?: string
}) {
  return (
    <div data-slot="statistic-item" className={cn('min-w-0 border-t border-l px-5 py-4', className)}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-1 font-mono text-lg tabular-nums">{value}</dd>
      {sub && <dd className="text-xs text-muted-foreground">{sub}</dd>}
    </div>
  )
}

export { Statistic, StatisticItem }
