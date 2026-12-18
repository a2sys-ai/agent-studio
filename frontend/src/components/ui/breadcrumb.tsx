import * as React from 'react'
import { Slot } from 'radix-ui'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'

// Parent paths only; the page header title names the
// current screen, so there is no current page item.
function Breadcrumb({ className, ...props }: React.ComponentProps<'nav'>) {
  const { t } = useTranslation()
  return (
    <nav aria-label={t('common.breadcrumb.label')} data-slot="breadcrumb" className={cn('min-w-0', className)} {...props} />
  )
}

function BreadcrumbList({ className, ...props }: React.ComponentProps<'ol'>) {
  return (
    <ol
      data-slot="breadcrumb-list"
      className={cn('flex min-w-0 items-center gap-2 text-[13px] text-muted-foreground', className)}
      {...props}
    />
  )
}

function BreadcrumbItem({ className, ...props }: React.ComponentProps<'li'>) {
  return <li data-slot="breadcrumb-item" className={cn('inline-flex min-w-0 items-center', className)} {...props} />
}

function BreadcrumbLink({
  asChild,
  className,
  ...props
}: React.ComponentProps<'a'> & { asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : 'a'
  return (
    <Comp
      data-slot="breadcrumb-link"
      className={cn(
        'max-w-[200px] truncate rounded-sm underline-offset-4 transition-colors outline-none hover:text-foreground hover:underline focus-visible:ring-3 focus-visible:ring-ring/50',
        className,
      )}
      {...props}
    />
  )
}

function BreadcrumbSeparator({ children, className, ...props }: React.ComponentProps<'li'>) {
  return (
    <li
      data-slot="breadcrumb-separator"
      role="presentation"
      aria-hidden="true"
      className={cn('text-subtle', className)}
      {...props}
    >
      {children ?? '/'}
    </li>
  )
}

export { Breadcrumb, BreadcrumbList, BreadcrumbItem, BreadcrumbLink, BreadcrumbSeparator }
