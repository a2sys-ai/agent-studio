import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  useAllDatasets,
  useDatasetStats,
  useDatasetTasks,
  useDatasets,
} from '@/api/queries/catalog'
import { useDatasetRuns } from '@/api/queries/runs'
import { useTaskSet, useTaskSets } from '@/api/queries/taskSets'
import { PageHeader } from '@/components/PageHeader'
import { Tooltip } from '@/components/Tooltip'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { cn } from '@/lib/utils'
import { pct } from '@/routes/experiments/stats'
import { DeleteTaskSetDialog } from '@/routes/datasets/DeleteTaskSetDialog'
import {
  belongsTo,
  benchmarkRuns,
  bestRunOf,
  deleteTip,
  difficultyCounts,
  hasMetadata,
  monthDay,
  shortVersion,
  statsByTask,
  titleOf,
  unfetchedText,
} from '@/routes/datasets/format'
import {
  CategoryTag,
  DifficultyBar,
  DifficultyPill,
  ExperimentChips,
  Fact,
  Facts,
  Flash,
  ResolvedValue,
  StatCell,
  StatHead,
  TaskSetStateChip,
} from '@/routes/datasets/parts'
import { TaskSetDialog } from '@/routes/datasets/TaskSetDialog'
import { TaskSheet } from '@/routes/datasets/TaskSheet'
import { UseInNewExperiment } from '@/routes/datasets/UseInNewExperiment'
import { useTaskSetActions } from '@/routes/datasets/useTaskSetActions'

/** One taskset: header, metrics and the table of its tasks. */
export function TaskSetPage({
  id,
  admin,
  flash,
  setFlash,
  onTaskSet,
  onDeleted,
}: {
  id: string
  admin: boolean
  flash: string
  setFlash: (message: string) => void
  onTaskSet: (id: string) => void
  /** After deletion, goes back to the dataset's Tasksets tab. */
  onDeleted: (dataset: string, version: string) => void
}) {
  const { t } = useTranslation()
  const { data: set, isPending, isError } = useTaskSet(id)
  const name = set?.dataset ?? ''
  const version = set?.dataset_version ?? ''
  const published = useDatasets()
  const all = useAllDatasets(admin)
  const dataset = (admin ? all : published).data?.find(
    (d) => d.name === name && d.version === version,
  )
  const tasks = useDatasetTasks(name, version)
  const stats = useDatasetStats(name, version)
  const { data: allSets, isError: setsFailed } = useTaskSets()
  const runsQuery = useDatasetRuns(name, version)
  const [sheet, setSheet] = useState<string | null>(null)
  const [using, setUsing] = useState(false)
  const actions = useTaskSetActions({
    allSets,
    onFlash: setFlash,
    onDuplicated: (created) => onTaskSet(created.id),
  })

  const datasetTitle = dataset ? titleOf(dataset) : name
  const back = [
    { to: '/datasets', label: 'Datasets' },
    {
      to: `/datasets?${new URLSearchParams({ dataset: name, version, tab: 'tasksets' })}`,
      label: datasetTitle || 'Dataset',
    },
  ]
  if (!set)
    return (
      <>
        <PageHeader back={{ to: '/datasets', label: 'Datasets' }} title="Taskset" />
        <Empty>
          {isPending || !isError ? (
            <EmptyTitle className="font-normal text-muted-foreground">
              {t('datasets.taskSet.loading')}
            </EmptyTitle>
          ) : (
            <>
              <EmptyTitle>{t('datasets.taskSet.failed')}</EmptyTitle>
              <EmptyDescription>{t('datasets.taskSet.failedHint')}</EmptyDescription>
            </>
          )}
        </Empty>
      </>
    )

  const included = new Set(set.task_names)
  const rows = (tasks.data ?? []).filter((t) => included.has(t.name))
  const byTask = statsByTask(stats.data?.tasks)
  const statsNote = stats.data === undefined ? unfetchedText(stats.isError) : ''
  const counts = difficultyCounts(rows)
  const runs = benchmarkRuns(runsQuery.data)
  const best = bestRunOf(runs.filter((run) => run.task_set_id === set.id))
  const frozen = set.locked || set.run_count > 0
  const sheetTask = sheet ? rows.find((t) => t.name === sheet) : undefined
  const visibleSets = allSets?.filter((s) => belongsTo(s, name, version))
  const dialogOpen = Boolean(using || actions.editing || actions.deleting)

  const adminButtons = (
    <>
      {!set.archived && (
        <Button
          size="sm"
          variant={set.published ? 'secondary' : 'default'}
          onClick={() => actions.publish(set, !set.published)}
        >
          {set.published ? 'Hide' : 'Publish'}
        </Button>
      )}
      <Button size="sm" variant="secondary" onClick={() => void actions.edit(set)}>
        Edit
      </Button>
      <Button size="sm" variant="secondary" onClick={() => void actions.duplicate(set)}>
        Duplicate
      </Button>
      <Button size="sm" variant="secondary" onClick={() => actions.archive(set, !set.archived)}>
        {set.archived ? 'Unarchive' : 'Archive'}
      </Button>
      {deleteTip(set) ? (
        <Tooltip label={deleteTip(set)}>
          <Button size="sm" variant="destructive" onClick={() => actions.remove(set)}>
            Delete
          </Button>
        </Tooltip>
      ) : (
        <Button size="sm" variant="destructive" onClick={() => actions.remove(set)}>
          Delete
        </Button>
      )}
    </>
  )

  return (
    <div className={sheet ? 'xl:pr-[560px]' : undefined}>
      <PageHeader back={back} title={set.name} />
      <Flash message={flash} onDismiss={() => setFlash('')} />

      <section className="mb-3 flex flex-wrap items-start gap-3.5 rounded-lg border bg-card px-4 py-3.5 shadow-xs">
        <div className="min-w-0">
          <p className="mb-1 text-[11px] font-semibold tracking-[0.1em] text-primary uppercase">
            Taskset · {datasetTitle}{' '}
            <span className="font-mono tracking-normal normal-case" title={version}>
              {shortVersion(version)}
            </span>
          </p>
          <h2 className="flex flex-wrap items-center gap-2 text-[17px] font-semibold">
            {set.name} <TaskSetStateChip set={set} />
          </h2>
          <p className="mt-1 max-w-[70ch] text-[13px] leading-relaxed text-muted-foreground">
            {set.description || (
              <span className="text-subtle">{t('datasets.taskSet.noDescription')}</span>
            )}
          </p>
        </div>
        <div className="ml-auto flex flex-wrap gap-1.5">
          {admin ? (
            adminButtons
          ) : (
            <Button size="sm" disabled={!set.published} onClick={() => setUsing(true)}>
              Use in New Experiment
            </Button>
          )}
        </div>
      </section>

      <Facts>
        <Fact
          label="Tasks"
          value={set.task_count}
          sub={`of ${dataset?.task_count ?? '–'} in ${datasetTitle}`}
        />
        <Fact
          label="Difficulty"
          value={
            <div className="mt-2">
              <DifficultyBar counts={counts} total={rows.length || 1} />
            </div>
          }
          sub={
            hasMetadata(rows)
              ? `easy ${counts.easy} · medium ${counts.medium} · hard ${counts.hard}`
              : tasks.data
                ? t('datasets.taskSet.noMetadata')
                : unfetchedText(tasks.isError)
          }
        />
        <Fact
          label="Best score"
          value={best ? pct(best.score) : '—'}
          sub={
            best
              ? t('datasets.taskSet.bestSub', {
                  count: set.run_count,
                  model: best.run.model,
                  date: monthDay(best.run.started_at ?? best.run.created_at),
                })
              : runsQuery.data
                ? t('datasets.taskSet.noRuns')
                : unfetchedText(runsQuery.isError)
          }
        />
        <Fact
          label="Used by"
          value={
            <span className="font-sans text-[13px] font-normal">
              <ExperimentChips experiments={set.experiments} />
            </span>
          }
          sub={t('datasets.taskSet.createdBy', {
            creator: set.creator,
            date: monthDay(set.created_at),
          })}
        />
      </Facts>

      {set.archived && (
        <p className="mb-2 rounded-lg border bg-panel-2 px-3 py-2 text-[12.5px] leading-relaxed text-muted-foreground">
          {t('datasets.taskSet.archivedNote')}
        </p>
      )}
      <p className="mb-2 text-xs text-muted-foreground">
        {admin
          ? frozen
            ? set.run_count > 0
              ? t('datasets.taskSet.frozenByRuns', { count: set.run_count })
              : t('datasets.taskSet.frozen')
            : t('datasets.taskSet.editable')
          : t('datasets.taskSet.userNote')}
      </p>

      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Task</TableHead>
            <TableHead>Difficulty</TableHead>
            <TableHead>Category</TableHead>
            <TableHead>Resolved</TableHead>
            <StatHead>Solve cost</StatHead>
            <StatHead>Solve time</StatHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {tasks.isPending || tasks.isError ? (
            <TableRow>
              <TableCell colSpan={6} className="text-muted-foreground">
                {tasks.isError
                  ? t('datasets.taskSet.tasksFailed')
                  : t('datasets.taskSet.loadingTasks')}
              </TableCell>
            </TableRow>
          ) : (
            rows.map((t) => {
              const stat = byTask.get(t.name)
              return (
                <TableRow
                  key={t.name}
                  data-task-row={t.name}
                  className={cn('cursor-pointer', sheet === t.name && 'bg-primary-weak')}
                  onClick={() => setSheet(t.name)}
                >
                  <TableCell className="font-mono text-xs whitespace-normal text-foreground">
                    {t.name}
                  </TableCell>
                  <TableCell>
                    <DifficultyPill value={t.difficulty} />
                  </TableCell>
                  <TableCell>
                    <CategoryTag value={t.category} />
                  </TableCell>
                  <TableCell>
                    <ResolvedValue stat={stat} unfetched={statsNote} />
                  </TableCell>
                  <StatCell stat={stat} kind="cost" unfetched={statsNote} />
                  <StatCell stat={stat} kind="time" unfetched={statsNote} />
                </TableRow>
              )
            })
          )}
        </TableBody>
      </Table>

      {dataset && sheetTask && (
        <TaskSheet
          dataset={dataset}
          task={sheetTask}
          stat={byTask.get(sheetTask.name)}
          statsNote={statsNote}
          runs={runs}
          sets={visibleSets}
          setsFailed={setsFailed}
          order={rows.map((t) => t.name)}
          paused={dialogOpen}
          onOpen={setSheet}
          onClose={() => setSheet(null)}
          onOpenTaskSet={(next) => {
            setSheet(null)
            onTaskSet(next)
          }}
        />
      )}
      {actions.editing && (
        <TaskSetDialog
          mode="edit"
          datasetTitle={datasetTitle}
          taskSet={actions.editing}
          onClose={actions.closeEdit}
          onSaved={(saved) => {
            actions.closeEdit()
            setFlash(t('datasets.messages.taskSetSaved', { name: saved.name }))
          }}
        />
      )}
      {actions.deleting && (
        <DeleteTaskSetDialog
          taskSet={actions.deleting}
          onClose={actions.closeDelete}
          onDeleted={() => {
            const gone = actions.deleting!
            actions.closeDelete()
            setFlash(
              gone.run_count
                ? t('datasets.messages.taskSetDeletedWithRuns', {
                    name: gone.name,
                    count: gone.run_count,
                  })
                : t('datasets.messages.taskSetDeleted', { name: gone.name }),
            )
            onDeleted(name, version)
          }}
        />
      )}
      {using && (
        <UseInNewExperiment
          datasetTitle={datasetTitle}
          sets={[set]}
          runs={runs}
          taskSetId={set.id}
          onClose={() => setUsing(false)}
        />
      )}
    </div>
  )
}
