import * as React from 'react'
import { Tabs as TabsPrimitive } from 'radix-ui'

import { cn } from '@/lib/utils'

type TabsVariant = 'default' | 'underline' | 'pill' | 'enclosed'

const TabsVariantContext = React.createContext<TabsVariant>('default')

// Attached tabs remove the gap so the active tab joins the content surface below.
function Tabs({ className, ...props }: React.ComponentProps<typeof TabsPrimitive.Root>) {
  return (
    <TabsPrimitive.Root
      data-slot="tabs"
      className={cn(
        'flex gap-3 data-[orientation=horizontal]:flex-col has-[>[data-variant=enclosed]]:gap-0',
        className,
      )}
      {...props}
    />
  )
}

const listClass: Record<TabsVariant, string> = {
  default:
    'flex gap-0.5 overflow-x-auto rounded-lg border bg-card p-0.5 data-[orientation=vertical]:grid data-[orientation=vertical]:w-56 data-[orientation=vertical]:content-start',
  underline: 'flex gap-6 overflow-x-auto shadow-[inset_0_-1px_0_var(--border)]',
  pill: 'flex gap-1 overflow-x-auto',
  enclosed: 'flex gap-0.5 overflow-x-auto px-2',
}

function TabsList({
  className,
  variant = 'default',
  ...props
}: React.ComponentProps<typeof TabsPrimitive.List> & { variant?: TabsVariant }) {
  return (
    <TabsVariantContext.Provider value={variant}>
      <TabsPrimitive.List
        data-slot="tabs-list"
        data-variant={variant}
        className={cn(listClass[variant], className)}
        {...props}
      />
    </TabsVariantContext.Provider>
  )
}

const triggerBase =
  "group/tabs-trigger inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-[13px] transition-colors outline-none focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4"

// Only the active tab gets color; inactive hover uses
// not-active so it never covers the active surface.
const triggerClass: Record<TabsVariant, string> = {
  default:
    'h-8 rounded-md px-3 text-muted-foreground not-data-[state=active]:hover:bg-secondary not-data-[state=active]:hover:text-foreground data-[state=active]:bg-primary-weak data-[state=active]:font-semibold data-[state=active]:text-primary data-[state=active]:shadow-[0_1px_4px_-1px_#0003] data-[orientation=vertical]:flex data-[orientation=vertical]:justify-between data-[orientation=vertical]:gap-3 data-[orientation=vertical]:px-2.5 data-[orientation=vertical]:text-left',
  underline:
    'relative h-10 border-b-2 border-transparent px-1 text-muted-foreground not-data-[state=active]:hover:border-input not-data-[state=active]:hover:text-foreground data-[state=active]:border-primary data-[state=active]:font-medium data-[state=active]:text-primary',
  pill: 'h-7 rounded-full bg-secondary px-3 text-xs font-medium text-foreground not-data-[state=active]:hover:brightness-95 data-[state=active]:bg-primary data-[state=active]:text-primary-foreground',
  enclosed:
    'relative h-9 rounded-t-md border border-transparent px-3.5 text-muted-foreground not-data-[state=active]:hover:text-foreground data-[state=active]:z-10 data-[state=active]:-mb-px data-[state=active]:border-border data-[state=active]:border-b-card data-[state=active]:bg-card data-[state=active]:font-medium data-[state=active]:text-foreground',
}

function TabsTrigger({ className, ...props }: React.ComponentProps<typeof TabsPrimitive.Trigger>) {
  const variant = React.useContext(TabsVariantContext)
  return (
    <TabsPrimitive.Trigger
      data-slot="tabs-trigger"
      className={cn(triggerBase, triggerClass[variant], className)}
      {...props}
    />
  )
}

function TabsCount({ className, ...props }: React.ComponentProps<'span'>) {
  return (
    <span
      data-slot="tabs-count"
      className={cn(
        'font-mono text-muted-foreground group-data-[state=active]/tabs-trigger:text-current group-data-[state=active]/tabs-trigger:opacity-75',
        className,
      )}
      {...props}
    />
  )
}

function TabsContent({ className, ...props }: React.ComponentProps<typeof TabsPrimitive.Content>) {
  return (
    <TabsPrimitive.Content
      data-slot="tabs-content"
      className={cn('min-w-0 flex-1 text-[13px] outline-none', className)}
      {...props}
    />
  )
}

export { Tabs, TabsList, TabsTrigger, TabsCount, TabsContent }
