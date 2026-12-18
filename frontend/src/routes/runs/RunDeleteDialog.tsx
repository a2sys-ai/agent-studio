import { Check, Trash2, TriangleAlert } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import { isUnfinished, useDeleteRun, useDeleteVariant, type RunSummary } from '@/api/queries/runs'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogImpact,
  DialogImpactRow,
  DialogTitle,
} from '@/components/Dialog'
import { Button } from '@/components/ui/button'
import { runPath } from '@/routes/runs/paths'

/**
 * Confirm deleting one repeat (`repeat`) or every repeat and fork of a Run.
 * Deleting the last repeat moves to Compare; the server also removes the Run if no fork remains.
 */
export function RunDeleteDialog({
  experimentId,
  variantId,
  label,
  repeats,
  forks,
  repeat,
  number,
  onClose,
}: {
  experimentId: string
  variantId: string
  label: string
  repeats: RunSummary[]
  forks: RunSummary[]
  repeat?: RunSummary
  number?: number
  onClose: () => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const removeVariant = useDeleteVariant()
  const last = repeat !== undefined && repeats.length === 1
  const compare = `/experiments/${experimentId}/compare`
  // The repeat and Run screens are the same RunScreen, so
  // without closing this would remain as a Run deletion.
  const removeRun = useDeleteRun(() => {
    onClose()
    void navigate(last ? compare : runPath(experimentId, variantId))
  })
  const pending = removeVariant.isPending || removeRun.isPending
  const error = removeVariant.error ?? removeRun.error
  const live = (repeat ? [repeat] : [...repeats, ...forks]).some(isUnfinished)

  const close = () => {
    if (pending) return
    onClose()
  }
  const destroy = () => {
    if (repeat) removeRun.mutate(repeat.id)
    else
      removeVariant.mutate(
        { variantId, arg: undefined },
        { onSuccess: () => void navigate(compare) },
      )
  }

  const repeatCount = t('runs.deleteDialog.repeatCount', { count: repeats.length })
  let gone = repeat
    ? t('runs.deleteDialog.goneRepeat', { number })
    : t('runs.deleteDialog.goneTargets', {
        targets: forks.length
          ? `${repeatCount}, ${t('runs.deleteDialog.forkCount', { count: forks.length })}`
          : repeatCount,
      })
  if (live) gone += t('runs.deleteDialog.goneLive')
  // Forks are rows of the same Run group, so while any
  // remain the server keeps the Run (`drop_empty_variants`).
  if (last && forks.length === 0) gone += t('runs.deleteDialog.goneLastRepeat')

  return (
    <Dialog open onOpenChange={(next) => !next && close()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle className="inline-flex items-center gap-2">
            <TriangleAlert aria-hidden className="size-4 text-crit" />
            {repeat ? t('runs.deleteDialog.titleRepeat') : t('runs.deleteDialog.titleRun')}
          </DialogTitle>
          <DialogDescription>
            <b className="font-semibold text-foreground">
              {label}
              {repeat && ` #${number}`}
            </b>
            . {t('runs.deleteDialog.cannotUndo')}
            {live && ` ${t('runs.deleteDialog.liveStopsFirst')}`}
          </DialogDescription>
        </DialogHeader>
        <DialogImpact className="border">
          <DialogImpactRow
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Trash2 aria-hidden className="size-3.5 text-crit" />
                <b className="font-semibold text-crit">{t('runs.deleteDialog.goneLabel')}</b>
              </span>
            }
          >
            {gone}
          </DialogImpactRow>
          <DialogImpactRow
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Check aria-hidden className="size-3.5 text-good" />
                <b className="font-semibold text-good">{t('runs.deleteDialog.keptLabel')}</b>
              </span>
            }
          >
            {t('runs.deleteDialog.kept')}
          </DialogImpactRow>
        </DialogImpact>
        {error && (
          <p role="alert" className="text-xs text-crit">
            {error.message}
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" disabled={pending} onClick={close}>
            Cancel
          </Button>
          <Button variant="danger" disabled={pending} onClick={destroy}>
            Delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
