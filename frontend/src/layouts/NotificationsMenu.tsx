import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import { useInbox, useMarkInboxSeen, type InboxStatus } from '@/api/queries/inbox'
import { NotificationButton } from '@/components/ui/app-header'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { StatusPill } from '@/components/ui/status-pill'
import { ago } from '@/routes/agents/lib/format'

const STATUS: Record<InboxStatus, { label: string; tone: 'good' | 'crit' | 'warn' | 'muted' }> = {
  completed: { label: 'Completed', tone: 'good' },
  succeeded: { label: 'Succeeded', tone: 'good' },
  failed: { label: 'Failed', tone: 'crit' },
  stopped: { label: 'Stopped', tone: 'muted' },
  stuck: { label: 'Stuck', tone: 'warn' },
  waiting: { label: 'Waiting', tone: 'warn' },
}

export function NotificationsMenu() {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const { data } = useInbox()
  const markSeen = useMarkInboxSeen()

  function onOpenChange(next: boolean) {
    setOpen(next)
    if (next && (data?.unread ?? 0) > 0) markSeen.mutate()
  }

  return (
    <Popover modal open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <NotificationButton count={data?.unread ?? 0} />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 gap-0 p-0">
        {data && data.items.length > 0 ? (
          <ul className="max-h-96 overflow-y-auto">
            {data.items.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  className="flex w-full flex-col gap-1 px-3 py-2.5 text-left hover:bg-accent"
                  onClick={() => {
                    setOpen(false)
                    navigate(item.link)
                  }}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className="truncate font-medium">{item.title}</span>
                    <StatusPill tone={STATUS[item.status].tone}>
                      {STATUS[item.status].label}
                    </StatusPill>
                  </span>
                  <span className="text-xs text-muted-foreground">{item.body}</span>
                  <span className="text-xs text-muted-foreground">{ago(item.created_at)}</span>
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-3 py-6 text-center text-sm text-muted-foreground">
            {t('common.notifications.empty')}
          </p>
        )}
      </PopoverContent>
    </Popover>
  )
}
