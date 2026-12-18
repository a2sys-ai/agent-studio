import * as React from 'react'

import { cn } from '@/lib/utils'

function Textarea({ className, rows = 3, ...props }: React.ComponentProps<'textarea'>) {
  return (
    <textarea
      data-slot="textarea"
      rows={rows}
      className={cn(
        'block min-h-16 w-full min-w-0 resize-y rounded-md border border-input bg-card px-2.5 py-2 text-[13px] leading-relaxed text-foreground transition-[border-color,box-shadow] outline-none placeholder:text-muted-foreground hover:border-muted-foreground/40 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:border-border disabled:bg-muted disabled:text-muted-foreground read-only:not-disabled:border-border read-only:not-disabled:bg-panel-2 aria-invalid:border-crit aria-invalid:ring-3 aria-invalid:ring-crit/20',
        className,
      )}
      {...props}
    />
  )
}

export { Textarea }
