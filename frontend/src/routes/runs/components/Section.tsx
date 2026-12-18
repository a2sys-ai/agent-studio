import type { ReactNode } from 'react'

import { cn } from '@/lib/utils'

/**
 * Section with a title row and content but no border; tables and Statistic bring their own,
 * so there is no outer box around them.
 */
export function Section({
  title,
  aside,
  right,
  className,
  children,
}: {
  title: ReactNode
  aside?: ReactNode
  right?: ReactNode
  className?: string
  children: ReactNode
}) {
  return (
    <section className={cn('min-w-0', className)}>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-baseline gap-2">
          <h2 className="text-[15px] font-semibold">{title}</h2>
          {aside != null && <span className="text-xs text-muted-foreground">{aside}</span>}
        </div>
        {right}
      </div>
      {children}
    </section>
  )
}

/**
 * Panel with a bordered surface, a header line, and helper text or controls at its right.
 * It holds at most one level of bordered boxes (table frame, Statistic, KeyValue, Alert).
 */
export function PanelBox({
  title,
  aside,
  right,
  flush = false,
  className,
  children,
}: {
  title: ReactNode
  aside?: ReactNode
  right?: ReactNode
  flush?: boolean
  className?: string
  children: ReactNode
}) {
  const note = aside != null && <span className="text-xs text-muted-foreground">{aside}</span>
  return (
    <section className={cn('min-w-0 overflow-hidden rounded-lg border bg-card', className)}>
      <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
        <div className="flex min-w-0 flex-wrap items-baseline gap-2">
          <h2 className="text-[14px] font-semibold">{title}</h2>
          {right && note}
        </div>
        {right ?? note}
      </div>
      <div className={flush ? undefined : 'p-4'}>{children}</div>
    </section>
  )
}

export function Hint({ className, children }: { className?: string; children: ReactNode }) {
  return <p className={cn('text-xs text-muted-foreground', className)}>{children}</p>
}

export const hint = 'text-xs text-muted-foreground'
export const mono = 'font-mono text-xs text-muted-foreground'
