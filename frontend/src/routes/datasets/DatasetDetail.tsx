import { Plus } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  useAllDatasets,
  useDatasetStats,
  useDatasetTasks,
  useDatasets,
  useSetDatasetPublished,
} from '@/api/queries/catalog'
import { useDatasetRuns } from '@/api/queries/runs'
import { useTaskSets } from '@/api/queries/taskSets'
import { PageHeader } from '@/components/PageHeader'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { AboutTab } from '@/routes/datasets/AboutTab'
import { DeleteTaskSetDialog } from '@/routes/datasets/DeleteTaskSetDialog'
import {
  belongsTo,
  benchmarkRuns,
  experimentsOf,
  statsByTask,
  titleOf,
  unfetchedText,
  type DatasetTab,
} from '@/routes/datasets/format'
import { ManageTab } from '@/routes/datasets/ManageTab'
import { publishFailure, setsFailedNewMessage } from '@/routes/datasets/messages'
import {
  Flash,
  PublishedBadge,
  SourceBadge,
  VersionMeta,
  WithReason,
} from '@/routes/datasets/parts'
import { pickKey, type Pick } from '@/routes/datasets/selection'
import { SelectionBar } from '@/routes/datasets/SelectionBar'
import { TaskSetDialog } from '@/routes/datasets/TaskSetDialog'
import { TasksetsTab } from '@/routes/datasets/TasksetsTab'
import { TaskSheet } from '@/routes/datasets/TaskSheet'
import { TasksTab } from '@/routes/datasets/TasksTab'
import { useTaskView } from '@/routes/datasets/taskView'
import { UsageTab } from '@/routes/datasets/UsageTab'
import { UseInNewExperiment } from '@/routes/datasets/UseInNewExperiment'
import { useTaskSetActions } from '@/routes/datasets/useTaskSetActions'

type NewSet = { dataset: string; version: string; preselected?: string[] }

export function DatasetDetail({
  admin,
  name,
  version,
  tab,
  picks,
  setPicks,
  flash,
  setFlash,
  onTab,
  onDataset,
  onTaskSet,
}: {
  admin: boolean
  name: string
  version: string
  tab: DatasetTab
  picks: Map<string, Pick>
  setPicks: (next: Map<string, Pick>) => void
  flash: string
  setFlash: (message: string) => void
  onTab: (tab: DatasetTab) => void
  onDataset: (name: string, version: string, tab?: DatasetTab) => void
  onTaskSet: (id: string) => void
}) {
  const { t } = useTranslation()
  const published = useDatasets()
  const all = useAllDatasets(admin)
  const list = admin ? all : published
  const dataset = list.data?.find((d) => d.name === name && d.version === version)
  const tasks = useDatasetTasks(name, version)
  const stats = useDatasetStats(name, version)
  const setsQuery = useTaskSets()
  const runsQuery = useDatasetRuns(name, version)
  const publish = useSetDatasetPublished()
  const [sheet, setSheet] = useState<{ name: string; order: string[] | null } | null>(null)
  const [newSet, setNewSet] = useState<NewSet | null>(null)
  const [using, setUsing] = useState(false)

  // Lists not received stay undefined so the screen does not call them empty.
  const sets = setsQuery.data?.filter((set) => belongsTo(set, name, version))
  const publishedSets = sets?.filter((set) => set.published)
  const runs = runsQuery.data && benchmarkRuns(runsQuery.data)
  const taskList = tasks.data ?? []
  const byTask = statsByTask(stats.data?.tasks)
  const statsNote = stats.data === undefined ? unfetchedText(stats.isError) : ''
  const view = useTaskView(taskList, byTask)
  const experiments = sets && experimentsOf(sets)
  const actions = useTaskSetActions({
    allSets: setsQuery.data,
    onFlash: setFlash,
    onDuplicated: (created) => onTaskSet(created.id),
  })
  const mine = new Set(
    [...picks.values()]
      .filter((p) => p.dataset === name && p.version === version)
      .map((p) => p.task),
  )
  const togglePick = (task: string) => {
    const next = new Map(picks)
    const key = pickKey({ dataset: name, version, task })
    if (next.has(key)) next.delete(key)
    else next.set(key, { dataset: name, version, task })
    setPicks(next)
  }
  const pickAll = (tasksToAdd: string[]) => {
    const next = new Map(picks)
    for (const task of tasksToAdd)
      next.set(pickKey({ dataset: name, version, task }), { dataset: name, version, task })
    setPicks(next)
  }

  if (!dataset)
    return (
      <>
        <PageHeader title="Dataset" back={{ to: '/datasets', label: 'Datasets' }} />
        {list.isPending ? (
          <Skeleton className="h-64" />
        ) : (
          <Empty>
            <EmptyTitle>{t('datasets.detail.notFound')}</EmptyTitle>
            <EmptyDescription>
              {list.isError
                ? t('datasets.messages.datasetsFailed')
                : t('datasets.detail.notFoundHint')}
            </EmptyDescription>
          </Empty>
        )}
      </>
    )

  const title = titleOf(dataset)
  const sheetTask = sheet ? taskList.find((t) => t.name === sheet.name) : undefined
  const dialogOpen = Boolean(newSet || using || actions.editing || actions.deleting)
  const openSheet = (task: string, order: string[] | null = null) => setSheet({ name: task, order })

  const headerActions = admin ? (
    <>
      <Button
        variant="secondary"
        disabled={publish.isPending}
        onClick={() =>
          publish.mutate(
            { name, version, published: !dataset.published },
            {
              onSuccess: () =>
                setFlash(
                  dataset.published
                    ? t('datasets.messages.datasetUnpublished', { name: title })
                    : t('datasets.messages.datasetPublished', { name: title }),
                ),
              onError: (error) => setFlash(publishFailure(error)),
            },
          )
        }
      >
        {dataset.published ? 'Unpublish' : 'Publish'}
      </Button>
      <Button variant="secondary" onClick={() => onTab('manage')}>
        Edit details
      </Button>
      <WithReason reason={setsQuery.isError ? setsFailedNewMessage() : ''}>
        <Button disabled={setsQuery.isError} onClick={() => setNewSet({ dataset: name, version })}>
          <Plus aria-hidden />
          New taskset
        </Button>
      </WithReason>
    </>
  ) : (
    <WithReason
      reason={
        !publishedSets
          ? unfetchedText(setsQuery.isError, 'tasksets')
          : publishedSets.length
            ? ''
            : t('datasets.detail.noPublishedSets')
      }
    >
      <Button disabled={!publishedSets?.length} onClick={() => setUsing(true)}>
        Use in New Experiment
      </Button>
    </WithReason>
  )

  return (
    <div className={sheet ? 'xl:pr-[560px]' : undefined}>
      <PageHeader
        back={{ to: '/datasets', label: 'Datasets' }}
        title={title}
        titleAside={
          <>
            <SourceBadge source={dataset.source} />
            <VersionMeta version={dataset.version} />
          </>
        }
        belowTitle={
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            {admin && <PublishedBadge published={dataset.published} />}
            <span>{dataset.task_count} tasks</span>
          </div>
        }
        actions={headerActions}
      />
      <Flash message={flash} onDismiss={() => setFlash('')} />
      <Tabs value={tab} onValueChange={(value) => onTab(value as DatasetTab)} className="mb-3">
        <TabsList aria-label="Dataset">
          <TabsTrigger value="about">About</TabsTrigger>
          <TabsTrigger value="tasks">Tasks ({dataset.task_count})</TabsTrigger>
          <TabsTrigger value="tasksets">Tasksets ({sets ? sets.length : '–'})</TabsTrigger>
          <TabsTrigger value="usage">Usage</TabsTrigger>
          {admin && <TabsTrigger value="manage">Manage</TabsTrigger>}
        </TabsList>
      </Tabs>

      {tab === 'about' && (
        <AboutTab
          dataset={dataset}
          tasks={tasks.data}
          tasksFailed={tasks.isError}
          stats={stats.data}
          statsFailed={stats.isError}
          statsByTask={byTask}
          runs={runs}
          onOpenTask={openSheet}
        />
      )}
      {tab === 'tasks' && (
        <TasksTab
          tasks={taskList}
          total={dataset.task_count}
          loading={tasks.isPending}
          failed={tasks.isError}
          stats={byTask}
          statsNote={statsNote}
          view={view}
          admin={admin}
          picked={mine}
          openTask={sheet?.name ?? null}
          compact={Boolean(sheet)}
          onTogglePick={togglePick}
          onPickAll={pickAll}
          onOpen={(task) => openSheet(task)}
        />
      )}
      {tab === 'tasksets' && (
        <TasksetsTab
          sets={sets}
          failed={setsQuery.isError}
          admin={admin}
          actions={{
            onOpen: onTaskSet,
            onEdit: (set) => void actions.edit(set),
            onDuplicate: (set) => void actions.duplicate(set),
            onDelete: actions.remove,
            onPublish: actions.publish,
          }}
        />
      )}
      {tab === 'usage' && (
        <UsageTab
          dataset={dataset}
          runs={runs}
          runsFailed={runsQuery.isError}
          stats={stats.data}
          statsFailed={stats.isError}
          experiments={experiments}
          setsFailed={setsQuery.isError}
        />
      )}
      {tab === 'manage' && admin && (
        <ManageTab
          key={`${dataset.name} ${dataset.version}`}
          dataset={dataset}
          tasks={tasks.data}
          sets={sets}
          experiments={experiments?.length}
          runs={runs?.length}
          onFlash={setFlash}
          onVersion={(next) => onDataset(name, next, 'manage')}
        />
      )}

      {admin && (
        <SelectionBar
          picks={picks}
          onClear={() => setPicks(new Map())}
          onCreate={(group) =>
            setNewSet({
              dataset: group[0].dataset,
              version: group[0].version,
              preselected: group.map((p) => p.task),
            })
          }
        />
      )}

      {sheet && sheetTask && (
        <TaskSheet
          dataset={dataset}
          task={sheetTask}
          stat={byTask.get(sheetTask.name)}
          statsNote={statsNote}
          // Used only for the repeat number in Run names. If not received, only the name is shown.
          runs={runs ?? []}
          sets={sets}
          setsFailed={setsQuery.isError}
          order={sheet.order ?? view.visible.map((t) => t.name)}
          paused={dialogOpen}
          picked={admin ? mine.has(sheetTask.name) : undefined}
          onTogglePick={admin ? () => togglePick(sheetTask.name) : undefined}
          onOpen={(task) => setSheet({ name: task, order: sheet.order })}
          onClose={() => setSheet(null)}
          onOpenTaskSet={(id) => {
            setSheet(null)
            onTaskSet(id)
          }}
        />
      )}

      {newSet && (
        <TaskSetDialog
          mode="new"
          datasetTitle={titleOf(
            list.data?.find((d) => d.name === newSet.dataset && d.version === newSet.version) ?? {
              title: '',
              name: newSet.dataset,
            },
          )}
          dataset={newSet.dataset}
          version={newSet.version}
          preselected={newSet.preselected}
          onClose={() => setNewSet(null)}
          onCreated={(created) => {
            if (newSet.preselected) setPicks(new Map())
            setNewSet(null)
            setFlash(
              created.published
                ? t('datasets.detail.taskSetCreatedPublished', { name: created.name })
                : t('datasets.detail.taskSetCreatedHidden', { name: created.name }),
            )
            onDataset(newSet.dataset, newSet.version, 'tasksets')
          }}
        />
      )}
      {actions.editing && (
        <TaskSetDialog
          mode="edit"
          datasetTitle={title}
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
          }}
        />
      )}
      {using && publishedSets && (
        <UseInNewExperiment
          datasetTitle={title}
          sets={publishedSets}
          // Used only to mark Best. If not received, Best is not shown.
          runs={runs ?? []}
          onClose={() => setUsing(false)}
        />
      )}
    </div>
  )
}
