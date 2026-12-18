import type { ReactNode } from 'react'

import { Empty, EmptyContent, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { TableCell, TableRow } from '@/components/ui/table'

export function TableNote({
  colSpan,
  title,
  description,
  action,
}: {
  colSpan: number
  title: string
  description?: string
  action?: ReactNode
}) {
  return (
    <TableRow>
      <TableCell colSpan={colSpan} className="p-3 whitespace-normal">
        <Empty size="sm" className="py-6">
          <EmptyTitle>{title}</EmptyTitle>
          {description && <EmptyDescription>{description}</EmptyDescription>}
          {action && <EmptyContent>{action}</EmptyContent>}
        </Empty>
      </TableCell>
    </TableRow>
  )
}

export function TableSkeleton({ colSpan }: { colSpan: number }) {
  return (
    <TableRow>
      <TableCell colSpan={colSpan} className="p-3">
        <Skeleton className="h-8" />
      </TableCell>
    </TableRow>
  )
}
