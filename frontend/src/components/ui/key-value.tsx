import * as React from 'react'

import { cn } from '@/lib/utils'

function KeyValue({ className, children, ...props }: React.ComponentProps<'div'>) {
  return (
    <div
      data-slot="key-value"
      className={cn('overflow-hidden rounded-lg border bg-card', className)}
      {...props}
    >
      <table className="w-full border-collapse text-[13px]">
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

function KeyValueRow({
  label,
  className,
  children,
  ...props
}: React.ComponentProps<'tr'> & { label: React.ReactNode }) {
  return (
    <tr data-slot="key-value-row" className={cn('border-b last:border-b-0', className)} {...props}>
      <th
        scope="row"
        className="w-36 border-r bg-secondary/60 px-3 py-2 text-left align-top text-xs leading-5 font-medium whitespace-nowrap text-muted-foreground"
      >
        {label}
      </th>
      <td className="px-3 py-2 align-top">{children}</td>
    </tr>
  )
}

export { KeyValue, KeyValueRow }
