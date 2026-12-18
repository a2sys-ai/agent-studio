import type { ComponentProps } from 'react'
import { useHref, useLinkClickHandler, type To } from 'react-router'

import { TextLink } from '@/components/ui/link'

/**
 * TextLink's asChild passes its arrow and external slots along with the child,
 * breaking Slot's single-child rule, so this passes href and click handling directly.
 */
export function RouterTextLink({
  to,
  onClick,
  ...props
}: Omit<ComponentProps<typeof TextLink>, 'href' | 'asChild'> & { to: To }) {
  const href = useHref(to)
  const go = useLinkClickHandler(to)
  return (
    <TextLink
      href={href}
      onClick={(event) => {
        onClick?.(event)
        if (!event.defaultPrevented) go(event)
      }}
      {...props}
    />
  )
}
