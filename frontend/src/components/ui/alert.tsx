import * as React from 'react'
import { InfoIcon, TriangleAlertIcon, type LucideIcon } from 'lucide-react'

import { cn } from '@/lib/utils'

type AlertTone = 'info' | 'warn' | 'crit'

const iconTone: Record<AlertTone, string> = {
  info: 'text-primary',
  warn: 'text-warn',
  crit: 'text-crit',
}

// info is guidance, not a warning, so it uses a circled i; warn and crit use a triangle
const toneIcon: Record<AlertTone, LucideIcon> = {
  info: InfoIcon,
  warn: TriangleAlertIcon,
  crit: TriangleAlertIcon,
}

// crit uses role=alert so it is read right away; the rest use status.
function Alert({
  tone = 'info',
  className,
  children,
  ...props
}: React.ComponentProps<'div'> & { tone?: AlertTone }) {
  const Icon = toneIcon[tone]
  return (
    <div
      data-slot="alert"
      data-tone={tone}
      role={tone === 'crit' ? 'alert' : 'status'}
      className={cn(
        'grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-3 rounded-[12px] border bg-card p-4 text-[13px] text-card-foreground has-data-[slot=alert-action]:grid-cols-[auto_minmax(0,1fr)_auto]',
        className,
      )}
      {...props}
    >
      <Icon aria-hidden="true" className={cn('row-span-2 mt-0.5 size-4', iconTone[tone])} />
      {children}
    </div>
  )
}

function AlertTitle({ className, ...props }: React.ComponentProps<'p'>) {
  return <p data-slot="alert-title" className={cn('col-start-2 font-medium', className)} {...props} />
}

function AlertDescription({ className, ...props }: React.ComponentProps<'p'>) {
  return (
    <p
      data-slot="alert-description"
      className={cn('col-start-2 text-muted-foreground [[data-slot=alert-title]+&]:mt-0.5', className)}
      {...props}
    />
  )
}

// One action at the right end: a link or a small secondary button
function AlertAction({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="alert-action"
      className={cn('col-start-3 row-span-2 row-start-1 self-start', className)}
      {...props}
    />
  )
}

export { Alert, AlertTitle, AlertDescription, AlertAction }
