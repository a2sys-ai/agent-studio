import * as React from 'react'

import { cn } from '@/lib/utils'

function Card({
  className,
  archived = false,
  ...props
}: React.ComponentProps<'article'> & { archived?: boolean }) {
  return (
    <article
      data-slot="card"
      data-archived={archived || undefined}
      className={cn(
        'group/card relative flex h-full flex-col rounded-lg border bg-card p-4 text-[13px] text-card-foreground transition-colors hover:border-primary-line',
        'data-archived:border-dashed data-archived:bg-panel-2 data-archived:hover:border-border',
        className,
      )}
      {...props}
    />
  )
}

function CardHeader({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="card-header"
      className={cn(
        'grid auto-rows-min items-start gap-x-3 has-data-[slot=card-action]:grid-cols-[minmax(0,1fr)_auto]',
        className,
      )}
      {...props}
    />
  )
}

function CardTitle({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="card-title"
      className={cn('text-[15px] leading-snug font-semibold', className)}
      {...props}
    />
  )
}

function CardDescription({ className, ...props }: React.ComponentProps<'p'>) {
  return (
    <p
      data-slot="card-description"
      className={cn('mt-1.5 line-clamp-2 text-muted-foreground', className)}
      {...props}
    />
  )
}

function CardAction({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="card-action"
      className={cn('col-start-2 row-span-2 row-start-1 self-start justify-self-end', className)}
      {...props}
    />
  )
}

function CardContent({ className, ...props }: React.ComponentProps<'div'>) {
  return <div data-slot="card-content" className={cn('mt-3', className)} {...props} />
}

// Two-column name and value grid at the bottom of a card.
function CardMeta({ className, ...props }: React.ComponentProps<'dl'>) {
  return (
    <dl
      data-slot="card-meta"
      className={cn('mt-4 grid grid-cols-2 gap-x-4 gap-y-2.5 border-t pt-3', className)}
      {...props}
    />
  )
}

function CardMetaItem({
  label,
  className,
  children,
}: {
  label: React.ReactNode
  className?: string
  children: React.ReactNode
}) {
  return (
    <div data-slot="card-meta-item" className="grid min-w-0 gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={cn('truncate', className)}>{children}</dd>
    </div>
  )
}

function CardFooter({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="card-footer"
      className={cn('mt-4 flex items-center justify-between gap-3 border-t pt-3', className)}
      {...props}
    />
  )
}

export {
  Card,
  CardHeader,
  CardTitle,
  CardDescription,
  CardAction,
  CardContent,
  CardMeta,
  CardMetaItem,
  CardFooter,
}
