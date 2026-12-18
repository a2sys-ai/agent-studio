import { useEffect, useRef, useState, type ComponentProps } from 'react'

import { cn } from '@/lib/utils'

/**
 * Dialog body that scrolls alone, with a shadow line below only while it overflows.
 * The outer DialogContent must be `flex max-h-[calc(100dvh-2rem)] flex-col` for this to shrink.
 */
export function DialogBody({ className, ...props }: ComponentProps<'form'>) {
  const ref = useRef<HTMLFormElement>(null)
  const [overflowing, setOverflowing] = useState(false)

  useEffect(() => {
    const body = ref.current
    if (!body) return
    const measure = () => setOverflowing(body.scrollHeight > body.clientHeight + 1)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(body)
    for (const child of body.children) observer.observe(child)
    return () => observer.disconnect()
  }, [])

  return (
    <form
      ref={ref}
      noValidate
      className={cn(
        '-mx-5 grid min-h-0 gap-4 overflow-y-auto px-5',
        overflowing && 'shadow-[0_1px_0_var(--border)]',
        className,
      )}
      {...props}
    />
  )
}
