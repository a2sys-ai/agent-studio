"use client"

import * as React from 'react'

import { cn } from '@/lib/utils'

// Row height. default is h-11; sm is h-8 for scanning
// long tables and still fits Tag and StatusPill (20px).
type TableSize = 'default' | 'sm'

const TableSizeContext = React.createContext<TableSize>('default')

// Wraps the table and its pagination bar in one border; only the table scrolls horizontally.
function Table({
  className,
  footer,
  size = 'default',
  ...props
}: React.ComponentProps<'table'> & { footer?: React.ReactNode; size?: TableSize }) {
  return (
    <div data-slot="table-container" className="overflow-hidden rounded-lg border bg-card">
      <div className="relative w-full overflow-x-auto">
        <TableSizeContext.Provider value={size}>
          <table
            data-slot="table"
            data-size={size}
            className={cn('w-full border-collapse text-[13px]', className)}
            {...props}
          />
        </TableSizeContext.Provider>
      </div>
      {footer && <div className="border-t">{footer}</div>}
    </div>
  )
}

function TableHeader({ className, ...props }: React.ComponentProps<'thead'>) {
  return <thead data-slot="table-header" className={cn('[&_tr]:border-b', className)} {...props} />
}

function TableBody({ className, ...props }: React.ComponentProps<'tbody'>) {
  return (
    <tbody
      data-slot="table-body"
      className={cn('[&_tr:last-child]:border-0', className)}
      {...props}
    />
  )
}

function TableFooter({ className, ...props }: React.ComponentProps<'tfoot'>) {
  return (
    <tfoot
      data-slot="table-footer"
      className={cn('border-t bg-secondary/60 font-medium [&>tr]:last:border-b-0', className)}
      {...props}
    />
  )
}

function TableRow({ className, ...props }: React.ComponentProps<'tr'>) {
  return (
    <tr
      data-slot="table-row"
      className={cn(
        'border-b transition-colors hover:bg-accent/60 has-aria-expanded:bg-accent/60 data-[state=selected]:bg-primary-weak/60 [thead_&]:hover:bg-transparent',
        className,
      )}
      {...props}
    />
  )
}

function TableHead({
  className,
  numeric = false,
  ...props
}: React.ComponentProps<'th'> & { numeric?: boolean }) {
  return (
    <th
      data-slot="table-head"
      className={cn(
        'h-9 bg-secondary/60 px-3 text-left align-middle text-xs font-medium whitespace-nowrap text-muted-foreground',
        numeric && 'text-right',
        className,
      )}
      {...props}
    />
  )
}

// numeric cells are right-aligned tabular mono so digits line up.
// Without size, the cell follows the Table size.
function TableCell({
  className,
  numeric = false,
  size,
  ...props
}: React.ComponentProps<'td'> & { numeric?: boolean; size?: TableSize }) {
  const tableSize = React.useContext(TableSizeContext)
  const cellSize = size ?? tableSize
  return (
    <td
      data-slot="table-cell"
      data-size={cellSize}
      className={cn(
        cellSize === 'sm' ? 'h-8' : 'h-11',
        'px-3 align-middle whitespace-nowrap',
        numeric && 'text-right font-mono tabular-nums',
        className,
      )}
      {...props}
    />
  )
}

function TableCaption({ className, ...props }: React.ComponentProps<'caption'>) {
  return (
    <caption
      data-slot="table-caption"
      className={cn('mt-4 text-xs text-muted-foreground', className)}
      {...props}
    />
  )
}

export {
  Table,
  TableHeader,
  TableBody,
  TableFooter,
  TableHead,
  TableRow,
  TableCell,
  TableCaption,
  type TableSize,
}
