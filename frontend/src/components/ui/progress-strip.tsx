import * as React from 'react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'

type TaskStatus = 'resolved' | 'failed' | 'running'

const STATUS_BG: Record<TaskStatus, string> = {
  resolved: 'bg-good',
  failed: 'bg-crit',
  running: 'bg-subtle/40',
}
const ORDER: TaskStatus[] = ['resolved', 'failed', 'running']

function ProgressStrip({
  statuses,
  className,
  ...props
}: React.ComponentProps<'div'> & { statuses: TaskStatus[] }) {
  const { t } = useTranslation()
  const counts = ORDER.map((s) => [s, statuses.filter((x) => x === s).length] as const).filter(
    ([, n]) => n > 0,
  )
  const summary = counts.map(([s, n]) => `${s} ${n}`).join(', ')
  return (
    <div data-slot="progress-strip" className={cn('grid gap-2', className)} {...props}>
      <div className="flex gap-[3px]" role="img" aria-label={t('common.progressStrip.summary', { count: statuses.length, summary })}>
        {statuses.map((s, i) => (
          <i key={i} title={s} className={cn('h-4 flex-1 rounded-[2px]', STATUS_BG[s])} />
        ))}
      </div>
      <div className="flex flex-wrap gap-4 text-xs text-muted-foreground" aria-hidden="true">
        {counts.map(([s, n]) => (
          <span key={s} className="inline-flex items-center gap-1.5">
            <i className={cn('size-2 rounded-[2px]', STATUS_BG[s])} />
            {s} <span className="font-mono tabular-nums">{n}</span>
          </span>
        ))}
      </div>
    </div>
  )
}

export { ProgressStrip, type TaskStatus }
