import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  fetchTaskSet,
  useCreateTaskSet,
  usePatchTaskSet,
  type TaskSet,
  type TaskSetSummary,
} from '@/api/queries/taskSets'
import { duplicateName } from '@/routes/datasets/format'
import { taskSetFailure } from '@/routes/datasets/messages'

/**
 * Taskset publish toggle, Archive, Duplicate, and the Edit and Delete dialogs.
 * The Tasksets tab and the taskset page share these actions and their messages.
 */
export function useTaskSetActions({
  allSets,
  onFlash,
  onDuplicated,
}: {
  /** undefined means it was not received. Without it the copy's name cannot be checked, so nothing is duplicated. */
  allSets: TaskSetSummary[] | undefined
  onFlash: (message: string) => void
  onDuplicated: (created: TaskSet) => void
}) {
  const { t } = useTranslation()
  const patch = usePatchTaskSet()
  const create = useCreateTaskSet()
  const [editing, setEditing] = useState<TaskSet | null>(null)
  const [deleting, setDeleting] = useState<TaskSetSummary | null>(null)

  const publish = (set: TaskSetSummary, next: boolean) =>
    patch.mutate(
      { id: set.id, body: { published: next } },
      {
        onSuccess: () =>
          onFlash(
            next
              ? t('datasets.taskSetActions.published', { name: set.name })
              : t('datasets.taskSetActions.hidden', { name: set.name }),
          ),
        onError: (error) => onFlash(taskSetFailure(t('datasets.messages.publishFailed'), error)),
      },
    )

  const archive = (set: TaskSetSummary, next: boolean) =>
    patch.mutate(
      { id: set.id, body: { archived: next } },
      {
        onSuccess: () =>
          onFlash(
            next
              ? t('datasets.taskSetActions.archived', { name: set.name })
              : t('datasets.taskSetActions.unarchived', { name: set.name }),
          ),
        onError: (error) => onFlash(taskSetFailure(t('datasets.messages.archiveFailed'), error)),
      },
    )

  const duplicate = async (set: TaskSetSummary) => {
    if (!allSets) {
      onFlash(t('datasets.messages.duplicateNameUnknown'))
      return
    }
    try {
      const source = await fetchTaskSet(set.id)
      const name = duplicateName(
        set.name,
        allSets.map((s) => s.name),
      )
      const created = await create.mutateAsync({
        name,
        description: source.description,
        dataset: source.dataset,
        dataset_version: source.dataset_version,
        task_names: source.task_names,
        published: false,
      })
      onFlash(t('datasets.taskSetActions.duplicated', { source: set.name, name }))
      onDuplicated(created)
    } catch (error) {
      onFlash(taskSetFailure(t('datasets.messages.duplicateFailed'), error as Error))
    }
  }

  const edit = async (set: TaskSetSummary) => {
    try {
      setEditing(await fetchTaskSet(set.id))
    } catch (error) {
      onFlash(taskSetFailure(t('datasets.messages.loadTaskSetFailed'), error as Error))
    }
  }

  return {
    publish,
    archive,
    duplicate,
    edit,
    editing,
    closeEdit: () => setEditing(null),
    deleting,
    remove: (set: TaskSetSummary) => setDeleting(set),
    closeDelete: () => setDeleting(null),
  }
}
