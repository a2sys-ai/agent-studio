import * as React from 'react'
import { cva, type VariantProps } from 'class-variance-authority'
import { Slot } from 'radix-ui'

import { cn } from '@/lib/utils'

const buttonVariants = cva(
  "group/button inline-flex shrink-0 items-center justify-center rounded-lg border border-transparent bg-clip-padding text-[13px] font-normal whitespace-nowrap transition-colors outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 active:not-aria-[haspopup]:translate-y-px disabled:pointer-events-none disabled:opacity-64 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-3.5",
  {
    variants: {
      variant: {
        default: 'bg-primary text-primary-foreground hover:bg-primary/90',
        secondary:
          'border-btn-line bg-card text-foreground hover:bg-secondary aria-expanded:bg-secondary',
        outline:
          'border-border bg-background hover:bg-muted hover:text-foreground aria-expanded:bg-muted',
        ghost: 'bg-secondary text-foreground hover:bg-input/60 aria-expanded:bg-input/60',
        destructive:
          'border-crit/30 bg-crit-weak text-crit hover:bg-crit/15 focus-visible:ring-crit/20',
        danger:
          'bg-crit text-white hover:bg-crit/90 focus-visible:ring-crit/30 dark:text-background',
        warning: 'border-warn/30 bg-warn-weak text-warn hover:bg-warn/15',
        success: 'border-good/30 bg-good-weak text-good hover:bg-good/15',
        link: 'text-primary underline-offset-4 hover:underline',
      },
      size: {
        default: 'h-8 gap-1.5 px-3',
        sm: 'h-7 gap-1 rounded-md px-2.5 text-xs',
        xs: "h-6 gap-1 rounded-md px-2 text-xs [&_svg:not([class*='size-'])]:size-3",
        lg: 'h-9 gap-1.5 px-3.5',
        icon: 'size-8',
        'icon-sm': 'size-7 rounded-md',
        'icon-xs': "size-6 rounded-md [&_svg:not([class*='size-'])]:size-3",
        'icon-lg': 'size-9',
      },
    },
    defaultVariants: {
      variant: 'default',
      size: 'default',
    },
  },
)

function Button({
  className,
  variant = 'default',
  size = 'default',
  asChild = false,
  ...props
}: React.ComponentProps<'button'> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean
  }) {
  const Comp = asChild ? Slot.Root : 'button'

  return (
    <Comp
      data-slot="button"
      data-variant={variant}
      data-size={size}
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  )
}

export { Button, buttonVariants }
