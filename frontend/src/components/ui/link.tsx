import * as React from 'react'
import { ArrowRightIcon, ArrowUpRightIcon } from 'lucide-react'
import { Slot } from 'radix-ui'

import { cn } from '@/lib/utils'

// arrow is for in-app navigation, external for other sites in
// a new tab. Pass mono via className for identifier links.
function TextLink({
  className,
  arrow,
  external,
  asChild = false,
  children,
  ...props
}: React.ComponentProps<'a'> & { arrow?: boolean; external?: boolean; asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : 'a'
  return (
    <Comp
      data-slot="text-link"
      className={cn(
        'inline-flex items-center gap-1 rounded-sm text-[13px] font-medium text-primary underline-offset-4 outline-none hover:underline focus-visible:ring-3 focus-visible:ring-ring/50',
        className,
      )}
      {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
      {...props}
    >
      {children}
      {arrow && <ArrowRightIcon aria-hidden="true" className="size-3" />}
      {external && <ArrowUpRightIcon aria-hidden="true" className="size-3" />}
    </Comp>
  )
}

export { TextLink }
