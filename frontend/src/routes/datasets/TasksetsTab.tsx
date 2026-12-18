import { useTranslation } from 'react-i18next'

import type { TaskSetSummary } from '@/api/queries/taskSets'
import { Tooltip } from '@/components/Tooltip'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { cn } from '@/lib/utils'
import { deleteTip, unfetchedText } from '@/routes/datasets/format'
import { setsFailedMessage } from '@/routes/datasets/messages'
import { ExperimentChips, PublishSwitch, TaskSetStateChip } from '@/routes/datasets/parts'

export type TaskSetActions = {
  onOpen: (id: string) => void
  onEdit: (set: TaskSetSummary) => void
  onDuplicate: (set: TaskSetSummary) => void
  onDelete: (set: TaskSetSummary) => void
  onPublish: (set: TaskSetSummary, next: boolean) => void
}

export function TasksetsTab({
  sets,
  failed,
  admin,
  actions,
}: {
  /** undefined means it was not received. */
  sets: TaskSetSummary[] | undefined
  failed: boolean
  admin: boolean
  actions: TaskSetActions
}) {
  const { t } = useTranslation()
  if (failed)
    return (
      <Alert tone="warn">
        <AlertDescription className="text-foreground">{setsFailedMessage()}</AlertDescription>
      </Alert>
    )
  if (!sets)
    return (
      <Empty>
        <EmptyTitle className="font-normal text-muted-foreground">
          {unfetchedText(false, 'tasksets')}
        </EmptyTitle>
      </Empty>
    )
  if (!sets.length)
    return (
      <Empty>
        <EmptyTitle className="font-normal text-muted-foreground">
          {admin ? t('datasets.tasksets.emptyAdmin') : t('datasets.tasksets.empty')}
        </EmptyTitle>
      </Empty>
    )
  return (
    <>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Taskset</TableHead>
            <TableHead className="text-right">Tasks</TableHead>
            <TableHead>Status</TableHead>
            <TableHead className="text-right">Runs</TableHead>
            <TableHead>Used by</TableHead>
            <TableHead>Description</TableHead>
            {admin && <TableHead />}
          </TableRow>
        </TableHeader>
        <TableBody>
          {sets.map((set) => (
            <TableRow
              key={set.id}
              className={cn('cursor-pointer', set.archived && 'text-muted-foreground')}
              onClick={() => actions.onOpen(set.id)}
            >
              <TableCell>
                <b>{set.name}</b>
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">{set.task_count}</TableCell>
              <TableCell>
                {admin && !set.archived ? (
                  <PublishSwitch
                    on={set.published}
                    label={set.published ? 'Published' : 'Hidden'}
                    title={
                      set.published
                        ? t('datasets.tasksets.publishedSwitch')
                        : t('datasets.tasksets.hiddenSwitch')
                    }
                    onChange={(next) => actions.onPublish(set, next)}
                  />
                ) : (
                  <TaskSetStateChip set={set} />
                )}
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">{set.run_count}</TableCell>
              <TableCell>
                <ExperimentChips experiments={set.experiments} />
              </TableCell>
              <TableCell
                className="max-w-[320px] truncate text-xs text-muted-foreground"
                title={set.description}
              >
                {set.description}
              </TableCell>
              {admin && (
                <TableCell
                  className="text-right whitespace-nowrap"
                  onClick={(event) => event.stopPropagation()}
                >
                  <span className="inline-flex gap-1">
                    <Button variant="secondary" size="xs" onClick={() => actions.onEdit(set)}>
                      Edit
                    </Button>
                    <Button variant="secondary" size="xs" onClick={() => actions.onDuplicate(set)}>
                      Duplicate
                    </Button>
                    {deleteTip(set) ? (
                      <Tooltip label={deleteTip(set)}>
                        <Button
                          variant="destructive"
                          size="xs"
                          onClick={() => actions.onDelete(set)}
                        >
                          Delete
                        </Button>
                      </Tooltip>
                    ) : (
                      <Button variant="destructive" size="xs" onClick={() => actions.onDelete(set)}>
                        Delete
                      </Button>
                    )}
                  </span>
                </TableCell>
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <p className="mt-2 text-xs text-muted-foreground">
        {admin ? t('datasets.tasksets.footnoteAdmin') : t('datasets.tasksets.footnote')}
      </p>
    </>
  )
}
