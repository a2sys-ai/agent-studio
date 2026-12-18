import { LoaderCircle } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { Button } from '@/components/ui/button'
import { useBundleDownload } from '@/routes/runs/components/useBundleDownload'

type DownloadBundleButtonProps = {
  runId: string
  /** One problem when set, otherwise the whole run. */
  task?: string
  /** Nothing to download yet, as with an unfinished problem; the button stays but is disabled. */
  disabled?: boolean
}

/**
 * Download trajectories and spans as one ZIP; failures show in a dialog.
 * The label avoids "results", which means scoring results in this app.
 */
export function DownloadBundleButton({ runId, task, disabled = false }: DownloadBundleButtonProps) {
  const { t } = useTranslation()
  const query = task ? `?task=${encodeURIComponent(task)}` : ''
  const bundle = useBundleDownload(`/api/runs/${runId}/bundle${query}`)

  return (
    <>
      <Button
        variant="secondary"
        size="sm"
        disabled={bundle.pending || disabled}
        title={
          task
            ? t('runs.downloadBundleButton.titleProblem')
            : t('runs.downloadBundleButton.titleRun')
        }
        onClick={() => void bundle.download()}
      >
        {bundle.pending && <LoaderCircle className="animate-spin" />}
        {bundle.pending ? 'Preparing…' : task ? 'Download problem data' : 'Download run data'}
      </Button>
      {bundle.errorDialog}
    </>
  )
}
