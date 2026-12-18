import type { ReactNode } from 'react'

import {
  Collapsible,
  CollapsibleContent,
  CollapsibleSummary,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import { cn } from '@/lib/utils'

/**
 * Collapsible box with a title and a summary readable while closed in the header row.
 * When closed, the line under the header overlaps the bottom border and reads as one line.
 */
export function Fold({
  title,
  summary,
  defaultOpen = false,
  className,
  children,
}: {
  title: ReactNode
  summary?: ReactNode
  defaultOpen?: boolean
  className?: string
  children: ReactNode
}) {
  return (
    <Collapsible
      defaultOpen={defaultOpen}
      className={cn('min-w-0 overflow-hidden rounded-md border bg-card', className)}
    >
      <CollapsibleTrigger className="border-b px-3 py-2.5 data-[state=closed]:-mb-px">
        <span className="text-[13px] font-medium text-foreground">{title}</span>
        {summary != null && (
          <CollapsibleSummary className="text-[13px]">{summary}</CollapsibleSummary>
        )}
      </CollapsibleTrigger>
      <CollapsibleContent className="p-3">{children}</CollapsibleContent>
    </Collapsible>
  )
}
