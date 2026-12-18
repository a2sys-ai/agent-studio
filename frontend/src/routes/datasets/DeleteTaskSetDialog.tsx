import { useTranslation } from 'react-i18next'

import { useDeleteTaskSet, type TaskSetSummary } from '@/api/queries/taskSets'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'
import { Button } from '@/components/ui/button'
import { taskSetFailure } from '@/routes/datasets/messages'

/** Delete a taskset. Runs that used it keep their results and task lists. */
export function DeleteTaskSetDialog({
  taskSet,
  onClose,
  onDeleted,
}: {
  taskSet: TaskSetSummary
  onClose: () => void
  onDeleted: () => void
}) {
  const { t } = useTranslation()
  const remove = useDeleteTaskSet()
  const runs = taskSet.run_count
  return (
    <Dialog open onOpenChange={(next) => !next && !remove.isPending && onClose()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle>Delete taskset</DialogTitle>
          <DialogDescription>{taskSet.name}</DialogDescription>
        </DialogHeader>
        <p className="text-[13px] leading-relaxed">
          {runs > 0
            ? t('datasets.deleteTaskSet.withRuns', { count: runs, name: taskSet.name })
            : t('datasets.deleteTaskSet.noRuns')}{' '}
          {t('datasets.deleteTaskSet.notPickable')}
        </p>
        {remove.error && (
          <p role="alert" className="text-xs text-crit">
            {taskSetFailure(t('datasets.messages.deleteFailed'), remove.error)}
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" disabled={remove.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="destructive"
            disabled={remove.isPending}
            onClick={() => remove.mutate(taskSet.id, { onSuccess: onDeleted })}
          >
            Delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
