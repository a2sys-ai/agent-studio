import { Download, LoaderCircle } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { useBundleDownload } from '@/routes/runs/components/useBundleDownload'

/** Exports a table as an .xlsx file the server writes from the same data as the screen. Below sm
 * only the icon shows, and `name` (title and accessible name) says what the file gets. A `body`
 * is posted as JSON for tables whose request does not fit in the path; `size` matches neighbors. */
export function TableExportButton({
  path,
  name,
  body,
  size = 'sm',
}: {
  path: string
  name: string
  body?: unknown
  size?: 'sm' | 'xs'
}) {
  const file = useBundleDownload(path, body)
  return (
    <>
      <Button
        variant="secondary"
        size={size}
        disabled={file.pending}
        title={name}
        aria-label={name}
        onClick={() => void file.download()}
        className={size === 'sm' ? 'max-sm:w-7 max-sm:px-0' : 'max-sm:w-6 max-sm:px-0'}
      >
        {file.pending ? <LoaderCircle className="animate-spin" /> : <Download />}
        <span className="max-sm:hidden">{file.pending ? 'Preparing…' : 'Export'}</span>
      </Button>
      {file.errorDialog}
    </>
  )
}
