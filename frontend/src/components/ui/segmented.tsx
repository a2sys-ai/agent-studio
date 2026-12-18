import * as React from 'react'
import { ToggleGroup as ToggleGroupPrimitive } from 'radix-ui'

import { cn } from '@/lib/utils'

// Picks one of two or three views. Clicking the active segment again does not turn it off.
function Segmented({
  value,
  onValueChange,
  size = 'default',
  className,
  ...props
}: Omit<
  React.ComponentProps<typeof ToggleGroupPrimitive.Root>,
  'type' | 'value' | 'defaultValue' | 'onValueChange'
> & {
  value: string
  onValueChange: (value: string) => void
  size?: 'default' | 'sm'
}) {
  return (
    <ToggleGroupPrimitive.Root
      type="single"
      data-slot="segmented"
      data-size={size}
      value={value}
      onValueChange={(v) => v && onValueChange(v)}
      className={cn(
        'group/segmented inline-flex items-stretch gap-0.5 rounded-lg bg-input/60 p-0.5',
        size === 'sm' ? 'h-7' : 'h-8',
        className,
      )}
      {...props}
    />
  )
}

function SegmentedItem({
  className,
  ...props
}: React.ComponentProps<typeof ToggleGroupPrimitive.Item>) {
  return (
    <ToggleGroupPrimitive.Item
      data-slot="segmented-item"
      className={cn(
        'inline-flex items-center gap-1.5 rounded-md px-3 text-[13px] font-medium whitespace-nowrap text-muted-foreground transition-colors outline-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-50 data-[state=on]:bg-card data-[state=on]:font-semibold data-[state=on]:text-foreground data-[state=on]:shadow-[0_1px_4px_-1px_#0003] group-data-[size=sm]/segmented:px-2.5 group-data-[size=sm]/segmented:text-xs',
        className,
      )}
      {...props}
    />
  )
}

export { Segmented, SegmentedItem }
