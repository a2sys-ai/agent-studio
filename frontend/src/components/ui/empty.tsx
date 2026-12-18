import * as React from 'react'

import { cn } from '@/lib/utils'

// sm is for places that already have a border, such as inside a table; it only shrinks the text.
function Empty({
  className,
  size = 'default',
  ...props
}: React.ComponentProps<'div'> & { size?: 'default' | 'sm' }) {
  return (
    <div
      data-slot="empty"
      data-size={size}
      className={cn(
        'group/empty grid justify-items-center gap-1.5 text-center whitespace-normal',
        size === 'default' ? 'rounded-lg border bg-card px-5 py-12' : 'gap-1',
        className,
      )}
      {...props}
    />
  )
}

function EmptyTitle({ className, ...props }: React.ComponentProps<'p'>) {
  return (
    <p
      data-slot="empty-title"
      className={cn(
        'text-[15px] font-semibold group-data-[size=sm]/empty:text-[13px] group-data-[size=sm]/empty:font-medium',
        className,
      )}
      {...props}
    />
  )
}

function EmptyDescription({ className, ...props }: React.ComponentProps<'p'>) {
  return (
    <p
      data-slot="empty-description"
      className={cn(
        'text-[13px] text-muted-foreground group-data-[size=sm]/empty:text-xs',
        className,
      )}
      {...props}
    />
  )
}

function EmptyContent({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="empty-content"
      className={cn('mt-2 flex justify-center gap-2', className)}
      {...props}
    />
  )
}

export { Empty, EmptyTitle, EmptyDescription, EmptyContent }
