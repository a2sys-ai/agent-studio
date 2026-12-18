import type { ComponentProps } from 'react'

import { cn } from '@/lib/utils'

/** Textarea styled to match Input's surface, border and focus ring. */
export function Textarea({ className, ...props }: ComponentProps<'textarea'>) {
  return (
    <textarea
      data-slot="textarea"
      className={cn(
        'min-h-24 w-full min-w-0 rounded-md border border-input bg-card px-2.5 py-2 text-[13px] text-foreground transition-[border-color,box-shadow] outline-none placeholder:text-muted-foreground read-only:not-disabled:border-border read-only:not-disabled:bg-panel-2 hover:border-muted-foreground/40 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:border-border disabled:bg-muted disabled:text-muted-foreground aria-invalid:border-crit aria-invalid:ring-3 aria-invalid:ring-crit/20',
        className,
      )}
      {...props}
    />
  )
}
