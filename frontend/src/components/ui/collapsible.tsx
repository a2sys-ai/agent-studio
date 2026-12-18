import * as React from 'react'
import { Collapsible as CollapsiblePrimitive, Slot } from 'radix-ui'
import { ChevronRightIcon } from 'lucide-react'

import { cn } from '@/lib/utils'

function Collapsible(props: React.ComponentProps<typeof CollapsiblePrimitive.Root>) {
  return <CollapsiblePrimitive.Root data-slot="collapsible" {...props} />
}

// With asChild, the chevron goes before the children of the passed element.
function CollapsibleTrigger({
  className,
  children,
  asChild = false,
  ...props
}: React.ComponentProps<typeof CollapsiblePrimitive.Trigger>) {
  return (
    <CollapsiblePrimitive.Trigger
      data-slot="collapsible-trigger"
      className={cn(
        'group/collapsible flex w-full min-w-0 items-center gap-1.5 rounded-[4px] text-left text-xs font-medium text-muted-foreground outline-none select-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-50 data-[state=open]:text-foreground',
        className,
      )}
      asChild={asChild}
      {...props}
    >
      <ChevronRightIcon
        aria-hidden="true"
        className="size-3.5 shrink-0 text-muted-foreground transition-transform group-data-[state=open]/collapsible:rotate-90 motion-reduce:transition-none"
      />
      {asChild ? <Slot.Slottable>{children}</Slot.Slottable> : children}
    </CollapsiblePrimitive.Trigger>
  )
}

function CollapsibleSummary({ className, ...props }: React.ComponentProps<'span'>) {
  return (
    <span
      data-slot="collapsible-summary"
      className={cn('min-w-0 truncate font-normal text-muted-foreground', className)}
      {...props}
    />
  )
}

function CollapsibleContent(props: React.ComponentProps<typeof CollapsiblePrimitive.Content>) {
  return <CollapsiblePrimitive.Content data-slot="collapsible-content" {...props} />
}

export { Collapsible, CollapsibleTrigger, CollapsibleSummary, CollapsibleContent }
