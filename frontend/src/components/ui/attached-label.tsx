import * as React from 'react'

import { cn } from '@/lib/utils'

// Label and field in one box, for view selects and inputs in toolbars above tables and charts.
function AttachedLabel({
  label,
  htmlFor,
  className,
  children,
  ...props
}: React.ComponentProps<'div'> & { label: React.ReactNode; htmlFor?: string }) {
  return (
    <div
      data-slot="attached-label"
      className={cn(
        'inline-flex h-8 max-w-full items-stretch rounded-md border border-input bg-card text-[13px] transition-[border-color,box-shadow] focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50 has-[[aria-expanded=true]]:border-ring has-[[aria-expanded=true]]:ring-3 has-[[aria-expanded=true]]:ring-ring/50',
        '[&>:not(label)]:h-full [&>:not(label)]:min-w-0 [&>:not(label)]:rounded-l-none [&>:not(label)]:border-0 [&>:not(label)]:bg-transparent [&>:not(label)]:shadow-none [&>:not(label)]:ring-0 [&>:not(label)]:outline-none [&>:not(label)]:focus-visible:ring-0 [&>:not(label)]:data-open:ring-0',
        className,
      )}
      {...props}
    >
      <label
        htmlFor={htmlFor}
        className="flex items-center rounded-l-[inherit] border-r border-input bg-secondary px-2.5 font-medium whitespace-nowrap text-muted-foreground"
      >
        {label}
      </label>
      {children}
    </div>
  )
}

export { AttachedLabel }
