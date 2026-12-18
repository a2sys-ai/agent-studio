import { TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiError, downloadFile } from '@/api/client'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/Dialog'

/** For downloads without a button, such as a menu item. A `body` is sent as JSON with POST. */
export function useBundleDownload(path: string, body?: unknown) {
  const { t } = useTranslation()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<{ message: string; requestId: string } | null>(null)

  async function download(): Promise<boolean> {
    setPending(true)
    try {
      await downloadFile(path, { body })
      return true
    } catch (caught) {
      setError({
        message: caught instanceof Error ? caught.message : String(caught),
        // Key for matching server logs; the route error screen shows it too.
        requestId: caught instanceof ApiError ? caught.requestId : '',
      })
      return false
    } finally {
      setPending(false)
    }
  }

  const errorDialog = (
    <Dialog open={error !== null} onOpenChange={(open) => !open && setError(null)}>
      {error && (
        <DialogContent>
          <div className="grid grid-cols-[2.125rem_minmax(0,1fr)] gap-x-3.5 gap-y-1 px-5 pt-5">
            <span className="row-span-2 grid size-8.5 place-items-center rounded-xl bg-crit-weak text-crit">
              <TriangleAlert className="size-4" />
            </span>
            <DialogTitle>{t('runs.bundleDownload.failedTitle')}</DialogTitle>
            <DialogDescription>{error.message}</DialogDescription>
            {error.requestId && (
              <p className="col-start-2 font-mono text-[11.5px] text-subtle">
                request id: {error.requestId}
              </p>
            )}
          </div>
          <div className="mt-4 flex justify-end border-t bg-panel-2 px-5 py-3">
            <DialogClose asChild>
              <Button variant="outline" size="sm">
                {t('runs.bundleDownload.close')}
              </Button>
            </DialogClose>
          </div>
        </DialogContent>
      )}
    </Dialog>
  )

  return { pending, download, errorDialog }
}
