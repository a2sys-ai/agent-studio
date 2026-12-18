import * as React from 'react'
import { Slot } from 'radix-ui'

import { cn } from '@/lib/utils'

function Input({ className, type, ...props }: React.ComponentProps<'input'>) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(
        'h-8 w-full min-w-0 rounded-md border border-input bg-card px-2.5 py-1 text-[13px] text-foreground transition-[border-color,box-shadow] outline-none placeholder:text-muted-foreground hover:border-muted-foreground/40 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:border-border disabled:bg-muted disabled:text-muted-foreground read-only:not-disabled:border-border read-only:not-disabled:bg-panel-2 aria-invalid:border-crit aria-invalid:ring-3 aria-invalid:ring-crit/20 file:inline-flex file:h-6 file:border-0 file:bg-transparent file:text-[13px] file:font-medium file:text-foreground',
        className,
      )}
      {...props}
    />
  )
}

// Attaches units, prefixes and − + buttons inside the
// field; the outer box draws the border and focus ring.
function InputGroup({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      role="group"
      data-slot="input-group"
      className={cn(
        'flex h-8 w-full min-w-0 items-stretch overflow-hidden rounded-md border border-input bg-card text-[13px] transition-[border-color,box-shadow] focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50 has-[input:read-only]:border-border has-[input:read-only]:bg-panel-2 has-aria-invalid:border-crit has-aria-invalid:ring-3 has-aria-invalid:ring-crit/20',
        '[&>input]:h-full [&>input]:min-w-0 [&>input]:flex-1 [&>input]:rounded-none [&>input]:border-0 [&>input]:bg-transparent [&>input]:ring-0 [&>input]:focus-visible:ring-0 [&>input]:aria-invalid:ring-0',
        className,
      )}
      {...props}
    />
  )
}

// Divider on the right when leading, on the left when trailing. Pass buttons with asChild.
function InputGroupAddon({
  className,
  asChild = false,
  ...props
}: React.ComponentProps<'span'> & { asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : 'span'
  return (
    <Comp
      data-slot="input-group-addon"
      className={cn(
        'flex shrink-0 items-center justify-center bg-secondary px-2.5 text-xs whitespace-nowrap text-muted-foreground not-last:border-r last:border-l [&_svg]:size-3.5',
        '[&:is(button)]:transition-colors [&:is(button)]:outline-none [&:is(button)]:hover:text-foreground [&:is(button)]:focus-visible:bg-input/60 [&:is(button)]:disabled:pointer-events-none [&:is(button)]:disabled:opacity-50',
        className,
      )}
      {...props}
    />
  )
}

export { Input, InputGroup, InputGroupAddon }
