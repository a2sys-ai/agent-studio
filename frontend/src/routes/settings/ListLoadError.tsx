import { useTranslation } from 'react-i18next'

import { Alert, AlertAction, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'

/**
 * Shown when a card's list fails to load; an empty
 * table would suggest the keys or tokens were gone.
 */
export function ListLoadError({
  title,
  onRetry,
  retrying,
}: {
  title: string
  onRetry: () => void
  retrying: boolean
}) {
  const { t } = useTranslation()
  return (
    <div className="px-5 py-3">
      <Alert tone="crit">
        <AlertTitle>{title}</AlertTitle>
        <AlertDescription>{t('settings.listLoadError.retryLater')}</AlertDescription>
        <AlertAction>
          <Button variant="secondary" size="sm" disabled={retrying} onClick={onRetry}>
            Retry
          </Button>
        </AlertAction>
      </Alert>
    </div>
  )
}
