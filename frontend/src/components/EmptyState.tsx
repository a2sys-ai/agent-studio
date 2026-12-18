import type { ReactNode } from 'react'

type EmptyStateProps = {
  title: string
  description?: string
  action?: ReactNode
}

/** Empty state inside a padded card. */
export function EmptyState({ title, description, action }: EmptyStateProps) {
  return (
    <div className="rounded-lg border bg-card shadow-xs">
      <div className="flex flex-col items-center gap-2 px-5 py-15 text-center text-[13px] text-subtle">
        <p>{title}</p>
        {description && <p className="max-w-md">{description}</p>}
        {action && <div className="mt-2">{action}</div>}
      </div>
    </div>
  )
}
