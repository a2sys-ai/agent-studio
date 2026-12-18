import * as React from 'react'
import { Switch as SwitchPrimitive } from 'radix-ui'

import { cn } from '@/lib/utils'

function Switch({ className, ...props }: React.ComponentProps<typeof SwitchPrimitive.Root>) {
  return (
    <SwitchPrimitive.Root
      data-slot="switch"
      className={cn(
        'peer relative inline-flex h-5 w-8 shrink-0 items-center rounded-full p-0.5 transition-colors outline-none after:absolute after:-inset-x-3 after:-inset-y-2 focus-visible:ring-3 focus-visible:ring-ring/50 aria-invalid:ring-3 aria-invalid:ring-crit/20 data-checked:bg-primary data-unchecked:bg-input data-disabled:cursor-not-allowed data-disabled:data-unchecked:bg-input/70 data-disabled:data-checked:bg-primary/50',
        className,
      )}
      {...props}
    >
      <SwitchPrimitive.Thumb
        data-slot="switch-thumb"
        className="pointer-events-none block size-4 rounded-full bg-card shadow-[0_1px_2px_#0003] transition-transform data-checked:translate-x-3 data-unchecked:translate-x-0 data-disabled:bg-card/70 dark:data-unchecked:bg-foreground dark:data-checked:bg-primary-foreground dark:data-disabled:bg-foreground/40"
      />
    </SwitchPrimitive.Root>
  )
}

export { Switch }
