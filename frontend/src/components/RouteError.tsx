import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import { isRouteErrorResponse, useRouteError } from 'react-router'

import { ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'

type Shown = {
  title: string
  detail: string
  /** Value for matching server logs; hidden when absent. */
  requestId?: string
}

function describe(error: unknown, t: TFunction): Shown {
  if (error instanceof ApiError) {
    return {
      title: t('common.routeError.status', { status: error.status }),
      detail: error.message,
      requestId: error.requestId,
    }
  }
  if (isRouteErrorResponse(error)) {
    return {
      title: t('common.routeError.status', { status: error.status }),
      detail: error.statusText,
    }
  }
  if (error instanceof Error) {
    return { title: t('common.routeError.renderFailed'), detail: error.message }
  }
  return { title: t('common.routeError.unknown'), detail: '' }
}

/** Receives every exception thrown below a route. */
export function RouteError() {
  const { t } = useTranslation()
  const { title, detail, requestId } = describe(useRouteError(), t)

  return (
    <div className="flex flex-col items-start gap-3 py-16">
      <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
      {detail && <p className="text-sm text-muted-foreground">{detail}</p>}
      {requestId && (
        <p className="font-mono text-xs text-muted-foreground">request id: {requestId}</p>
      )}
      <Button variant="outline" size="sm" onClick={() => window.location.reload()}>
        Retry
      </Button>
    </div>
  )
}
