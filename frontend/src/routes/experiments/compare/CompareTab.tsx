import { useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  useCompareReports,
  useUpdateCompareReport,
  type CompareReport,
} from '@/api/queries/compareReports'
import { useCompareCandidates, useExperiments, type Experiment } from '@/api/queries/experiments'
import { useCompare, useCompareStats } from '@/api/queries/insights'
import { RUNS_KEY, useRuns, type RunSummary } from '@/api/queries/runs'
import { useTaskSetNames } from '@/api/queries/taskSets'
import { MarkdownBody } from '@/components/MarkdownBody'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tag } from '@/components/ui/tag'
import { AttachedSelect } from '@/routes/experiments/AttachedSelect'
import { AddGroupDialog } from '@/routes/experiments/compare/AddGroupDialog'
import { ConditionsTab } from '@/routes/experiments/compare/ConditionsTab'
import { EditRunsDialog } from '@/routes/experiments/compare/EditRunsDialog'
import { MatrixTab } from '@/routes/experiments/compare/MatrixTab'
import { H2, Muted } from '@/routes/experiments/compare/parts'
import { SUB } from '@/routes/experiments/compare/labels'
import { reportMetricLabel } from '@/routes/experiments/compare/labels'
import { continuousScoringOf } from '@/routes/runs/scoring'
import { DeleteReportDialog, ReportDialog } from '@/routes/experiments/compare/ReportDialog'
import {
  comparedOf,
  countedOf,
  EMPTY_SETUP,
  groupNameOf,
  isComparable,
  MAX_COMPARED,
  orderOf,
  reportLayoutOf,
  reportSampleOf,
  requestOf,
  setupOfReport,
  statsGroupsOf,
  toggled,
  type CompareSetup,
} from '@/routes/experiments/compare/selection'
import { StabilityTab } from '@/routes/experiments/compare/StabilityTab'
import { SummaryTable } from '@/routes/experiments/compare/SummaryTable'
import { TaskTab } from '@/routes/experiments/compare/TaskTab'
import { TableExportButton } from '@/routes/runs/components/TableExportButton'
import {
  benchmarkRunsOf,
  personOf,
  stampOf,
  tasksetKeyOf,
  shortTasksetLabel,
  tasksetLabelOf,
  tasksetsOf,
  variantsOf,
} from '@/routes/experiments/stats'

const VIEWS = [
  { value: 'tasks', label: 'By task' },
  { value: 'stability', label: 'Stability' },
  { value: 'matrix', label: 'Model × Agent ref' },
  { value: 'conditions', label: 'Conditions' },
] as const
type View = (typeof VIEWS)[number]['value']

type Dialog =
  | { kind: 'editRuns'; id: string }
  | { kind: 'report' }
  | { kind: 'deleteReport' }
  | { kind: 'addGroup' }

/** Compares up to six checked Runs of one taskset with the Baseline; each taskset keeps its setup. */
export function CompareTab({ experiment }: { experiment: Experiment }) {
  const { t } = useTranslation()
  const { data: runs, isPending, error: runsError } = useRuns()
  const names = useTaskSetNames()
  const { data: experiments } = useExperiments()
  const { data: reports } = useCompareReports(experiment.id)
  const queryClient = useQueryClient()
  const updateReport = useUpdateCompareReport()

  const all = useMemo(() => runs ?? [], [runs])
  const own = useMemo(() => benchmarkRunsOf(all, experiment.id), [all, experiment.id])
  const tasksets = useMemo(() => tasksetsOf(own), [own])
  const [picked, setPicked] = useState<string | null>(null)
  const key = picked && tasksets.includes(picked) ? picked : (tasksets[0] ?? null)
  const [setups, setSetups] = useState<Record<string, CompareSetup>>({})
  const setup = (key && setups[key]) || EMPTY_SETUP
  const update = (change: (now: CompareSetup) => CompareSetup) => {
    if (key) setSetups((now) => ({ ...now, [key]: change(now[key] ?? EMPTY_SETUP) }))
  }
  const [reportId, setReportId] = useState<string | null>(null)
  const report = reports?.find((r) => r.id === reportId) ?? null
  const [view, setView] = useState<View>('tasks')
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const [picksReset, setPicksReset] = useState(0)
  // Set when a taskset first opens and changed only by Refresh.
  const [stamps, setStamps] = useState<Record<string, string>>({})
  if (key && !stamps[key]) setStamps((now) => ({ ...now, [key]: new Date().toISOString() }))

  const sample = key ? (own.find((run) => tasksetKeyOf(run) === key) ?? null) : null
  const ownVariants = useMemo(
    () => variantsOf(own.filter((run) => key && tasksetKeyOf(run) === key)),
    [own, key],
  )
  const otherVariants = useMemo(
    () =>
      variantsOf(
        all.filter(
          (run) =>
            run.kind === 'benchmark' &&
            run.experiment_id !== experiment.id &&
            setup.imported.includes(run.variant_id),
        ),
      ),
    [all, experiment.id, setup.imported],
  )
  const order = orderOf(setup, ownVariants, otherVariants)
  const { request, baseline } = requestOf(setup, order)
  const compare = useCompare(request, baseline)
  const statsRows = statsGroupsOf(setup, order)
  const stats = useCompareStats(statsRows.groups)
  const statsById = new Map(statsRows.ids.map((id, index) => [id, stats.data?.[index] ?? null]))
  const candidates = useCompareCandidates(experiment.id, sample)
  const candidateVariants = useMemo(
    () => variantsOf(candidates.data ?? []).filter(isComparable),
    [candidates.data],
  )
  const experimentNames = new Map((experiments ?? []).map((e) => [e.id, e.name]))
  const tasksetName = sample ? tasksetLabelOf(sample, names) : ''
  const runsById = useMemo(() => new Map(all.map((run) => [run.id, run])), [all])

  if (isPending) return <Skeleton className="h-64" />
  // A Run list not received is not shown as no Runs.
  if (!runs)
    return (
      <Empty>
        <EmptyTitle>{t('experiments.compareTab.runsLoadFailed')}</EmptyTitle>
        {runsError && <EmptyDescription>{runsError.message}</EmptyDescription>}
      </Empty>
    )
  if (!key || !sample)
    return (
      <Empty>
        <EmptyTitle>{t('experiments.compareTab.noRuns')}</EmptyTitle>
      </Empty>
    )

  const openReport = (id: string) => {
    const chosen = reports?.find((r) => r.id === id)
    if (!chosen) return
    const reportSample = reportSampleOf(chosen, runsById)
    const reportKey = reportSample ? tasksetKeyOf(reportSample) : key
    const variants = new Map(
      variantsOf(all.filter((run) => run.kind === 'benchmark')).map((v) => [v.id, v]),
    )
    setSetups((now) => ({
      ...now,
      [reportKey]: setupOfReport(chosen, runsById, variants, experiment.id),
    }))
    setPicked(reportKey)
    setReportId(id)
  }
  const saveCurrent = (target: CompareReport) =>
    updateReport.mutate({ id: target.id, ...reportLayoutOf(setup, order) })
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: RUNS_KEY, exact: true })
    void compare.refetch()
    void stats.refetch()
    setStamps((now) => ({ ...now, [key]: new Date().toISOString() }))
  }
  const room = MAX_COMPARED - order.checked.length
  // The Summary table as a file: the checked Runs in row order, differences against the Baseline.
  const exportButton = request && (
    <TableExportButton
      size="xs"
      name={t('experiments.compare.exportButton', { count: request.groups.length })}
      path="/api/insights/compare/summary.xlsx"
      body={{ ...request, baseline }}
    />
  )
  const editRuns = dialog?.kind === 'editRuns' ? order.variants.get(dialog.id) : undefined

  return (
    <>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <AttachedSelect
          label="Taskset"
          id="cmp-ts"
          value={key}
          onChange={(value) => {
            setPicked(value)
            setReportId(null)
          }}
          options={tasksets.map((k) => {
            const first = own.find((run) => tasksetKeyOf(run) === k)!
            const count = variantsOf(own.filter((run) => tasksetKeyOf(run) === k)).length
            return {
              value: k,
              label: `${shortTasksetLabel(tasksetLabelOf(first, names))} (${count} runs)`,
            }
          })}
        />
        <span className="flex-1" />
        {reports && reports.length > 0 && (
          <span className="inline-block min-w-64">
            <Select value={reportId ?? ''} onValueChange={openReport}>
              <SelectTrigger id="cmp-reports" aria-label="Saved reports" className="w-full">
                <SelectValue placeholder="Saved reports" />
              </SelectTrigger>
              <SelectContent>
                {reports.map((r) => (
                  <SelectItem key={r.id} value={r.id}>
                    {r.title} · {reportTasksetOf(r, runsById, names)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </span>
        )}
        <Button
          variant="secondary"
          disabled={order.checked.length < 2}
          title={order.checked.length < 2 ? t('experiments.compareTab.needTwoGroups') : undefined}
          onClick={() => setDialog({ kind: 'report' })}
        >
          Save report
        </Button>
      </div>

      {report && (
        <div className="mb-4 rounded-lg border bg-card px-4 py-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex flex-wrap items-center gap-2">
              <Tag>Report</Tag>
              <b className="text-[13px]">{report.title}</b>
              <Tag>
                Primary ·{' '}
                {reportMetricLabel(
                  report.primary_metric,
                  continuousScoringOf(
                    order.ids.flatMap((id) => order.variants.get(id)?.repeats ?? []),
                  ) !== null,
                )}
              </Tag>
              <Muted>
                {personOf(report.creator)} · {stampOf(report.updated_at)}
              </Muted>
            </span>
            <span className="flex items-center gap-1.5">
              <Button
                variant="secondary"
                size="xs"
                disabled={updateReport.isPending || order.checked.length < 2}
                title={
                  order.checked.length < 2 ? t('experiments.compareTab.needTwoGroups') : undefined
                }
                onClick={() => saveCurrent(report)}
              >
                Update report
              </Button>
              <Button variant="ghost" size="xs" onClick={() => setDialog({ kind: 'deleteReport' })}>
                Delete
              </Button>
              <Button variant="ghost" size="xs" onClick={() => setReportId(null)}>
                Close
              </Button>
            </span>
          </div>
          {report.question && (
            <p className="mt-1.5 text-[13px]">
              <Muted>Question</Muted> {report.question}
            </p>
          )}
          {report.description && (
            <div className="mt-1">
              <MarkdownBody>{report.description}</MarkdownBody>
            </div>
          )}
          <p className={`${SUB} mt-1.5`}>{t('experiments.compareTab.reportNote')}</p>
        </div>
      )}

      <H2
        title="Summary"
        small={`${t('experiments.compareTab.summaryCount', {
          runs: order.ids.length + setup.deleted.length,
          checked: order.checked.length,
          max: MAX_COMPARED,
        })}${order.hidden ? t('experiments.compareTab.hiddenRuns', { count: order.hidden }) : ''}`}
      />
      {order.baseDeleted && (
        <Alert tone="warn" className="mb-2">
          <AlertDescription>{t('experiments.compareTab.baselineDeleted')}</AlertDescription>
        </Alert>
      )}
      {compare.error && (
        <Alert tone="crit" className="mb-2">
          <AlertDescription>{compare.error.message}</AlertDescription>
        </Alert>
      )}
      {stats.error && (
        <Alert tone="crit" className="mb-2">
          <AlertDescription>{stats.error.message}</AlertDescription>
        </Alert>
      )}
      {order.base ? (
        <div className="mb-2 flex flex-wrap items-center gap-2 text-[13px]">
          <Tag>Baseline</Tag>
          <b>{groupNameOf(setup, order.base)}</b>
          <Muted>{t('experiments.compareTab.baselineNote')}</Muted>
          <span className="flex-1" />
          <Muted>
            {stamps[key]
              ? t('experiments.compareTab.aggregatedAt', { time: stampOf(stamps[key]) })
              : ''}
            {t('experiments.compareTab.commonTasks', {
              tasks: compare.data?.tasks_in_scope ?? '–',
            })}
          </Muted>
          <Button
            variant="secondary"
            size="xs"
            title={t('experiments.compareTab.refreshTip')}
            onClick={refresh}
          >
            Refresh
          </Button>
          {exportButton}
        </div>
      ) : (
        order.ids.length > 0 && (
          // The line keeps its own height unless the export button joins it.
          <div className={exportButton ? 'mb-2 flex flex-wrap items-center gap-2' : 'mb-2'}>
            <Muted>{t('experiments.compareTab.noBaseline')}</Muted>
            {exportButton && <span className="flex-1" />}
            {exportButton}
          </div>
        )
      )}
      <SummaryTable
        experimentId={experiment.id}
        setup={setup}
        order={order}
        result={compare.data ?? undefined}
        pending={compare.isFetching}
        own={statsById}
        ownPending={stats.isFetching}
        experimentNames={experimentNames}
        tasksetName={tasksetName}
        candidates={candidates.isSuccess ? candidateVariants.length : null}
        actions={{
          onToggle: (id) => update((now) => ({ ...now, checked: toggled(order, id) })),
          onAll: (on) =>
            update((now) => ({
              ...now,
              checked: on
                ? order.ids
                    .filter((id) => countedOf(now, order.variants.get(id)!).length > 0)
                    .slice(0, MAX_COMPARED)
                : order.base
                  ? [order.base.id]
                  : [],
            })),
          onBaseline: (id) => update((now) => ({ ...now, baseline: id })),
          onEditRuns: (id) => setDialog({ kind: 'editRuns', id }),
          onRemove: (id) =>
            update((now) => ({
              ...now,
              imported: now.imported.filter((x) => x !== id),
              checked: order.checked.filter((x) => x !== id),
              baseline: now.baseline === id ? undefined : now.baseline,
            })),
          onRename: (id, name) =>
            update((now) => ({ ...now, names: { ...now.names, [id]: name } })),
          onDropDeleted: (id) =>
            update((now) => ({
              ...now,
              deleted: now.deleted.filter((group) => group.id !== id),
              baseline: now.baseline === id ? undefined : now.baseline,
            })),
          onAddGroup: () => setDialog({ kind: 'addGroup' }),
        }}
      />

      <Tabs value={view} activationMode="manual" className="mt-5">
        <TabsList aria-label="Compare views">
          {VIEWS.map((v) => (
            <TabsTrigger key={v.value} value={v.value} onClick={() => setView(v.value)}>
              {v.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
      {view === 'tasks' && (
        <TaskTab
          setup={setup}
          compared={comparedOf(order)}
          base={order.base}
          experimentId={experiment.id}
          experimentNames={experimentNames}
          result={compare.data ?? undefined}
          taskFilter={setup.taskFilter}
          onTaskFilter={(taskFilter) => update((now) => ({ ...now, taskFilter }))}
          picksReset={picksReset}
        />
      )}
      {view === 'stability' && (
        <StabilityTab
          setup={setup}
          compared={comparedOf(order)}
          base={order.base}
          result={compare.data ?? undefined}
        />
      )}
      {view === 'matrix' && (
        <MatrixTab setup={setup} compared={comparedOf(order)} result={compare.data ?? undefined} />
      )}
      {view === 'conditions' && (
        <ConditionsTab
          setup={setup}
          columns={order.ids.map((id) => order.variants.get(id)!)}
          base={order.base}
        />
      )}

      {editRuns && (
        <EditRunsDialog
          name={groupNameOf(setup, editRuns)}
          variant={editRuns}
          excluded={setup.excluded[editRuns.id] ?? []}
          onSave={(excluded) => {
            update((now) => ({ ...now, excluded: { ...now.excluded, [editRuns.id]: excluded } }))
            setPicksReset((now) => now + 1)
          }}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'report' && (
        <ReportDialog
          experimentId={experiment.id}
          report={report}
          setup={setup}
          order={order}
          layout={(baselineId) => {
            const next = { ...setup, baseline: baselineId }
            return reportLayoutOf(next, orderOf(next, ownVariants, otherVariants))
          }}
          onSaved={(saved, baselineId) => {
            if (baselineId !== undefined) update((now) => ({ ...now, baseline: baselineId }))
            setReportId(saved.id)
          }}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'deleteReport' && report && (
        <DeleteReportDialog
          report={report}
          onDeleted={() => setReportId(null)}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'addGroup' && (
        <AddGroupDialog
          tasksetName={tasksetName}
          candidates={candidateVariants}
          experimentNames={experimentNames}
          imported={setup.imported}
          room={room + order.checked.filter((id) => setup.imported.includes(id)).length}
          onSave={(imported) =>
            update((now) => {
              const kept = order.checked.filter(
                (id) => !now.imported.includes(id) || imported.includes(id),
              )
              const checked = [...kept, ...imported.filter((id) => !kept.includes(id))]
              const dropped = now.imported.filter((id) => !imported.includes(id))
              return {
                ...now,
                imported,
                checked,
                baseline:
                  typeof now.baseline === 'string' && dropped.includes(now.baseline)
                    ? undefined
                    : now.baseline,
              }
            })
          }
          onClose={() => setDialog(null)}
        />
      )}
    </>
  )
}

/** Empty when every group's Runs were deleted. */
function reportTasksetOf(
  report: CompareReport,
  runs: Map<string, RunSummary>,
  names: Map<string, string>,
) {
  const sample = reportSampleOf(report, runs)
  return sample ? tasksetLabelOf(sample, names) : '–'
}
