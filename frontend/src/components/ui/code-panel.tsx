import * as React from 'react'

import { cn } from '@/lib/utils'

// Colors are variables scoped to the panel; text inside
// uses text-(--code-muted) and text-(--code-error).
const CODE_VARS =
  '[--code:oklch(0.21_0.028_262)] [--code-fg:oklch(0.92_0.01_255)] [--code-muted:oklch(0.66_0.02_258)] [--code-error:oklch(0.75_0.13_25)] dark:[--code:oklch(0.13_0.012_262)] dark:[--code-muted:oklch(0.62_0.02_258)]'

function CodePanel({
  title,
  action,
  className,
  children,
  ...props
}: React.ComponentProps<'pre'> & { title?: React.ReactNode; action?: React.ReactNode }) {
  const hasHeader = title !== undefined || action !== undefined
  return (
    <div data-slot="code-panel" className={cn('overflow-hidden rounded-lg bg-(--code)', CODE_VARS)}>
      {hasHeader && (
        <div className="flex items-center justify-between gap-3 px-4 py-2.5 text-xs text-(--code-muted)">
          <span className="font-mono">{title}</span>
          {action}
        </div>
      )}
      <pre
        className={cn(
          'overflow-x-auto px-4 pb-4 font-mono text-xs leading-6 text-(--code-fg)',
          !hasHeader && 'pt-4',
          className,
        )}
        {...props}
      >
        {children}
      </pre>
    </div>
  )
}

function CodePanelAction({ className, ...props }: React.ComponentProps<'button'>) {
  return (
    <button
      type="button"
      data-slot="code-panel-action"
      className={cn(
        'inline-flex h-6 items-center rounded-[4px] bg-white/15 px-2 font-medium text-(--code-fg) outline-none hover:bg-white/25 focus-visible:ring-2 focus-visible:ring-white/50',
        className,
      )}
      {...props}
    />
  )
}

export { CodePanel, CodePanelAction }
