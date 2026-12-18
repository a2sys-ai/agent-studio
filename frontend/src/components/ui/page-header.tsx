import * as React from 'react'

import { cn } from '@/lib/utils'

function PageHeader({
  title,
  status,
  meta,
  actions,
  className,
  ...props
}: Omit<React.ComponentProps<'div'>, 'title'> & {
  title: React.ReactNode
  status?: React.ReactNode
  meta?: React.ReactNode
  actions?: React.ReactNode
}) {
  return (
    <div
      data-slot="page-header"
      className={cn('flex flex-wrap items-start justify-between gap-4', className)}
      {...props}
    >
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="font-heading text-[24px] font-semibold">{title}</h1>
          {status}
        </div>
        {meta}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  )
}

// One line under the title with name and value pairs side by side.
function PageHeaderMeta({ className, ...props }: React.ComponentProps<'dl'>) {
  return (
    <dl
      data-slot="page-header-meta"
      className={cn('mt-2 flex flex-wrap gap-x-6 gap-y-1 text-[13px]', className)}
      {...props}
    />
  )
}

function PageHeaderMetaItem({
  label,
  className,
  children,
  ...props
}: React.ComponentProps<'div'> & { label: React.ReactNode }) {
  return (
    <div data-slot="page-header-meta-item" className={cn('flex gap-2', className)} {...props}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0">{children}</dd>
    </div>
  )
}

export { PageHeader, PageHeaderMeta, PageHeaderMetaItem }
