import { ChevronRight } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { cn } from '@/lib/utils'

/**
 * Collapsible with a title and a summary readable while closed, styled like Collapsible.
 * `plain` keeps only the header row without a box.
 */
export function FoldBox({
  title,
  summary,
  plain = false,
  defaultOpen = false,
  className,
  children,
}: {
  title: ReactNode
  summary?: ReactNode
  plain?: boolean
  defaultOpen?: boolean
  className?: string
  children: ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div
      data-slot="collapsible"
      data-state={open ? 'open' : 'closed'}
      className={cn(!plain && 'overflow-hidden rounded-md border bg-card', className)}
    >
      <button
        type="button"
        data-slot="collapsible-trigger"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className={cn(
          'flex w-full min-w-0 items-center gap-1.5 rounded-[4px] text-left text-xs font-medium text-muted-foreground outline-none select-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50',
          !plain && 'rounded-none px-3 py-2.5',
          !plain && open && 'border-b',
          plain && open && 'text-foreground',
        )}
      >
        <ChevronRight
          aria-hidden
          className={cn('size-3.5 shrink-0 transition-transform', open && 'rotate-90')}
        />
        {plain ? title : <span className="text-[13px] text-foreground">{title}</span>}
        {summary !== undefined && (
          <span
            data-slot="collapsible-summary"
            className={cn(
              'min-w-0 truncate font-normal text-muted-foreground',
              !plain && 'ml-auto',
            )}
          >
            {summary}
          </span>
        )}
      </button>
      {open && (
        <div data-slot="collapsible-content" className={plain ? 'mt-2' : 'p-3'}>
          {children}
        </div>
      )}
    </div>
  )
}
