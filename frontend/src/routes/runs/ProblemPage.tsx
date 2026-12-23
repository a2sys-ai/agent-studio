import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useMemo, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, Navigate, useLocation, useParams, useSearchParams } from 'react-router'

import { runtimeOf, useRuntimes } from '@/api/queries/agents'
import { useExperiment } from '@/api/queries/experiments'
import {
  isUnfinished,
  useProblem,
  useRun,
  useRunCauses,
  useRunProgress,
  useRunResults,
  useTrace,
  type AnalysisCause,
  type ProblemDetail,
  type ProblemResult,
  type RunDetail,
  type RunSummary,
  type ScoreConfig,
} from '@/api/queries/runs'
import { useTaskSet } from '@/api/queries/taskSets'
import { useTaskDefinition } from '@/api/queries/tasks'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { RouterTextLink } from '@/components/RouterTextLink'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusPill } from '@/components/ui/status-pill'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import i18n from '@/i18n'
import { ForkPanel } from '@/routes/fork/ForkPanel'
import { NotFoundPage } from '@/routes/NotFoundPage'
import { ExperimentsHeader } from '@/routes/experiments/ExperimentsHeader'
import { isMissing } from '@/routes/experiments/missing'
import { modelShortOf, pct, shortTasksetLabel, variantLabelOf } from '@/routes/experiments/stats'
import { DownloadBundleButton } from '@/routes/runs/components/DownloadBundleButton'
import { hint } from '@/routes/runs/components/Section'
import { ScoreMeter } from '@/routes/runs/components/ScoreParts'
import { formatScore, formatScoreCell, isAccuracy, scoreRangeOf } from '@/routes/runs/scoring'
import { causeLabelOf } from '@/routes/runs/repeatProblems'
import { compact, costOf, datasetOf, hitRate, taskName, taskTotalOf } from '@/routes/runs/format'
import { problemPath, repeatPath, type ProblemTab } from '@/routes/runs/paths'
import { FilesTab } from '@/routes/runs/problem/FilesTab'
import { ProblemPanel, TrialPanel } from '@/routes/runs/problem/OverviewPanels'
import { RunlogTab } from '@/routes/runs/problem/RunlogTab'
import {
  MedianMeter,
  ProblemPill,
  ResultMark,
  ShareBar,
  StatItem,
} from '@/routes/runs/problem/parts'
import {
  CAUSE_LABEL,
  clock,
  finishedStatus,
  liveStatus,
  median,
  sameTask,
  secondsOf,
  turnsOf,
  type ProblemStatus,
} from '@/routes/runs/problem/state'
import { Timeline } from '@/routes/runs/problem/Timeline'
import { repeatIndexOf, useVariantRuns } from '@/routes/runs/variant'
import { traceModel } from '@/routes/trace/format'
import { TraceView } from '@/routes/trace/TraceView'

const UNKNOWN: ProblemStatus = { state: 'failed', label: '', tone: null }

const TABS: { value: ProblemTab; label: string }[] = [
  { value: 'overview', label: 'Overview' },
  { value: 'trace', label: 'Trace' },
  { value: 'runlog', label: 'Run log' },
  { value: 'files', label: 'Files' },
]

/**
 * One problem of one repeat, with Overview, Evaluation, Trace, Run log and Files tabs.
 * The tabs share one screen, so the selected span and file survive switching.
 */
export function ProblemPage() {
  const { experimentId = '', runId = '', variantId = '', task = '' } = useParams()
  const { pathname } = useLocation()
  const [params] = useSearchParams()
  const tab: ProblemTab = pathname.endsWith('/trace')
    ? 'trace'
    : pathname.endsWith('/runlog')
      ? 'runlog'
      : pathname.endsWith('/files')
        ? 'files'
        : pathname.endsWith('/evaluation')
          ? 'evaluation'
          : 'overview'
  const { data: run, isPending, error } = useRun(runId)
  // An evidence link back to this screen follows the URL's
  // file; the picked file stays after it leaves the URL.
  const fileParam = params.get('file')
  const [file, setFile] = useState<string | null>(fileParam)
  const [seenFile, setSeenFile] = useState(fileParam)
  if (fileParam !== seenFile) {
    setSeenFile(fileParam)
    if (fileParam) setFile(fileParam)
  }

  if (!run) {
    if (!isPending && isMissing(error)) return <NotFoundPage />
    return (
      <>
        <ExperimentsHeader
          back={[
            { to: '/experiments', label: 'Experiments' },
            { to: `/experiments/${experimentId}`, label: 'Experiment' },
            { to: repeatPath(experimentId, variantId, runId), label: 'Run' },
          ]}
          title={taskName(task)}
        />
        {isPending ? (
          <Skeleton className="h-64" />
        ) : (
          <Empty>
            <EmptyTitle>Run not found</EmptyTitle>
            {error?.message && <EmptyDescription>{error.message}</EmptyDescription>}
          </Empty>
        )}
      </>
    )
  }
  return (
    <Problem
      run={run}
      variantId={variantId}
      task={task}
      tab={tab}
      file={file}
      onFile={setFile}
      span={params.get('span')}
    />
  )
}

function Problem({
  run,
  variantId,
  task,
  tab,
  file,
  onFile,
  span,
}: {
  run: RunDetail
  variantId: string
  task: string
  tab: ProblemTab
  file: string | null
  onFile: (path: string) => void
  span: string | null
}) {
  const { t } = useTranslation()
  const live = isUnfinished(run)
  const { data: runtimes } = useRuntimes()
  const { repeats } = useVariantRuns(variantId)
  const problem = useProblem(run.id, task)
  const progress = useRunProgress(run.id, live)
  const results = useRunResults(run.id, !live)
  const causes = useRunCauses(run.id, live)
  const definition = useTaskDefinition(run.benchmark, run.subset, taskName(task))
  const taskset = useTaskSet(run.task_set_id ?? '')
  const liveTrial = progress.data?.trials.find((one) => sameTask(one.task, task))
  const trial = problem.data?.trial_name ?? liveTrial?.trial ?? null
  const trace = useTrace(run.id, trial ?? '', live)
  const nodes = trace.data?.nodes
  const model = useMemo(() => (nodes && nodes.length ? traceModel(nodes) : null), [nodes])
  // Whether the trace pane was ever opened; afterwards it
  // stays mounted but hidden so the span selection survives.
  const [traceOpened, setTraceOpened] = useState(tab === 'trace')
  if (tab === 'trace' && !traceOpened) setTraceOpened(true)
  // Only runtimes that receive `AGENT_LOG` leave an execution log (`writes_runlog`).
  const writesRunlog = runtimeOf(runtimes, run.agent_runtime)?.takes_log_level ?? false
  const tabList = writesRunlog ? TABS : TABS.filter((one) => one.value !== 'runlog')
  const traceTo = (spanId: string) =>
    `${problemPath(run, task, 'trace')}?span=${encodeURIComponent(spanId)}`

  const method = run.scoring_method
  const status: ProblemStatus | null = live
    ? liveStatus(liveTrial, run.scoring)
    : finishedStatus(problem.data, results.data, task, run.scoring)
  const result = results.data?.find((one) => sameTask(one.task, task))
  const failedTests = (problem.data?.tests ?? []).filter((test) => test.status !== 'passed').length
  // Failed only in tests, without an exception; Trace says so first when no span failed.
  const testsFailed =
    status?.state === 'failed' && !live && !problem.data?.exception_type && failedTests > 0
      ? { count: failedTests, overviewTo: problemPath(run, task, 'overview') }
      : null
  const empty = status?.state === 'queued' || status?.state === 'notrun'

  const tabs = (
    <Tabs value={tab} activationMode="manual">
      <TabsList variant="underline" aria-label={t('runs.problemPage.tabsLabel')}>
        {tabList.map((one) => (
          <TabsTrigger key={one.value} value={one.value} asChild>
            <Link to={problemPath(run, task, one.value)}>{one.label}</Link>
          </TabsTrigger>
        ))}
      </TabsList>
    </Tabs>
  )

  return (
    <>
      <Head
        run={run}
        repeats={repeats}
        task={task}
        tab={tab}
        status={status}
        problem={problem.data ?? null}
      />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-5">
        {empty ? (
          <>
            {tabs}
            <Empty>
              <EmptyTitle>
                {status?.state === 'queued'
                  ? t('runs.problemPage.queued')
                  : t('runs.problemPage.notRun')}
              </EmptyTitle>
            </Empty>
          </>
        ) : (
          <>
            <Kpis
              scoring={run.scoring}
              method={method}
              verifierModel={run.verifier_model ?? null}
              status={status}
              problem={problem.data ?? null}
              result={result}
              results={results.data}
              live={live}
              tools={model ? model.ordered.filter((node) => node.kind === 'tool').length : null}
              turns={model ? model.ordered.filter((node) => node.kind === 'turn').length : null}
              llm={model ? model.ordered.filter((node) => node.kind === 'llm').length : null}
            />
            {tabs}
            {tab === 'overview' && (
              <Overview
                run={run}
                task={task}
                // Status is unknown until the detail or result list
                // loads; the panel still draws with failure wording.
                status={status ?? UNKNOWN}
                problem={problem}
                live={live}
                preparing={liveTrial?.phase === 'env'}
                trial={trial}
                model={model}
                cause={causes.data?.[task] ?? causes.data?.[taskName(task)] ?? null}
                definition={definition}
                taskset={taskset.data?.name ?? shortTasksetLabel(datasetOf(run))}
              />
            )}
            {/* Runs without an execution log go to Overview (bookmarks, shared links). */}
            {tab === 'runlog' && !writesRunlog && (
              <Navigate replace to={problemPath(run, task, 'overview')} />
            )}
            {tab === 'runlog' && writesRunlog && (
              <RunlogTab runId={run.id} trial={trial} live={live} model={model} traceTo={traceTo} />
            )}
            {tab === 'files' && (
              <FilesTab
                runId={run.id}
                task={task}
                problem={problem.data ?? null}
                live={live}
                chosen={file}
                onChoose={onFile}
                scoring={run.scoring}
              />
            )}
            {traceOpened && (
              <div hidden={tab !== 'trace'} data-trace-panel>
                <div className="grid gap-4">
                  <TraceView
                    runId={run.id}
                    trial={trial ?? ''}
                    live={live}
                    collectsTrace={runtimeOf(runtimes, run.agent_runtime)?.collects_trace}
                    runtime={run.agent_runtime}
                    forked={run.kind === 'fork'}
                    place={{ experiment_id: run.experiment_id, variant_id: run.variant_id }}
                    span={span}
                    testsFailed={testsFailed}
                  />
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </>
  )
}

/** Task order: the run's task list if present, otherwise the order results arrived. */
function taskOrder(run: RunDetail, results: ProblemResult[] | undefined) {
  if (run.task_names?.length) return run.task_names
  return (results ?? []).map((one) => one.task)
}

function Head({
  run,
  repeats,
  task,
  tab,
  status,
  problem,
}: {
  run: RunDetail
  repeats: RunSummary[]
  task: string
  tab: ProblemTab
  status: ProblemStatus | null
  problem: ProblemDetail | null
}) {
  const { t } = useTranslation()
  const { data: experiment } = useExperiment(run.experiment_id)
  const results = useRunResults(run.id, !isUnfinished(run))
  const order = taskOrder(run, results.data)
  const at = order.findIndex((name) => sameTask(name, task))
  // Neighbor addresses use the output-side name
  // (`<suite>/<task>`), which the problem list opens with.
  const neighbor = (offset: number) => {
    const name = at < 0 ? undefined : order[at + offset]
    if (name === undefined) return null
    const full = results.data?.find((one) => sameTask(one.task, name))?.task ?? name
    return problemPath(run, full, tab)
  }
  const prev = neighbor(-1)
  const next = neighbor(1)
  const rep = repeatIndexOf(repeats, run.id)
  const check = problem?.reward_hacking
  const finished = status && ['resolved', 'failed', 'scored', 'stopped'].includes(status.state)

  return (
    <ExperimentsHeader
      back={[
        { to: '/experiments', label: 'Experiments' },
        { to: `/experiments/${run.experiment_id}`, label: experiment?.name ?? 'Experiment' },
        {
          to: repeatPath(run.experiment_id, run.variant_id, run.id),
          label: variantLabelOf(run),
          suffix: `#${rep || 1}`,
        },
      ]}
      title={taskName(task)}
      status={
        status && (
          <>
            <ProblemPill state={status.state} label={status.label} tone={status.tone} />
            {check?.outcome === 'fail' && <StatusPill tone="warn">reward check fail</StatusPill>}
          </>
        )
      }
      below={
        <div className="mt-2 flex flex-wrap items-center gap-2 text-[13px]">
          <span>{variantLabelOf(run)}</span>
          {rep > 0 && (
            <RouterTextLink
              to={repeatPath(run.experiment_id, run.variant_id, run.id)}
              className="font-mono"
            >
              #{rep}
            </RouterTextLink>
          )}
          <span className={hint}>
            · task {at < 0 ? '?' : at + 1} / {order.length || taskTotalOf(run)}
          </span>
          {repeats.length > 0 && (
            <>
              <span className={hint}>· {t('runs.problemPage.otherRepeats')}</span>
              <span
                className="inline-flex items-center gap-0.5"
                aria-label={t('runs.problemPage.otherRepeatsLabel')}
              >
                {repeats.map((one, index) => (
                  <RepeatMark
                    key={one.id}
                    repeat={one}
                    number={index + 1}
                    task={task}
                    on={one.id === run.id}
                    scoring={run.scoring}
                  />
                ))}
              </span>
            </>
          )}
        </div>
      }
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <NavButton to={prev}>
            <ChevronLeft />
            Prev
          </NavButton>
          <NavButton to={next}>
            Next
            <ChevronRight />
          </NavButton>
          <DownloadBundleButton runId={run.id} task={task} disabled={!finished} />
        </div>
      }
    />
  )
}

function NavButton({ to, children }: { to: string | null; children: ReactNode }) {
  if (!to)
    return (
      <Button variant="secondary" size="sm" disabled>
        {children}
      </Button>
    )
  return (
    <Button variant="secondary" size="sm" asChild>
      <Link to={to}>{children}</Link>
    </Button>
  )
}

/** Result cell of the same task in another repeat, linking to that problem. */
function RepeatMark({
  repeat,
  number,
  task,
  on,
  scoring,
}: {
  repeat: RunSummary
  number: number
  task: string
  on: boolean
  scoring: ScoreConfig
}) {
  const live = isUnfinished(repeat)
  const results = useRunResults(repeat.id, !live)
  const progress = useRunProgress(repeat.id, live)
  const causes = useRunCauses(repeat.id, live)
  const row = results.data?.find((one) => sameTask(one.task, task))
  const status = live
    ? liveStatus(
        progress.data?.trials.find((one) => sameTask(one.task, task)),
        scoring,
      )
    : finishedStatus(null, results.data, task, scoring)
  const cause = causes.data?.[row?.task ?? task]
  const label = `#${number} ${status?.label ?? ''}`.trim()
  const title = cause ? `${label} · ${causeLabelOf(cause)}` : label
  return (
    <Link to={problemPath(repeat, row?.task ?? task)} title={title} aria-label={label}>
      <ResultMark
        state={status?.state ?? null}
        tone={status?.tone ?? null}
        text={
          status?.state === 'scored' && row?.reward != null
            ? formatScoreCell(scoring, row.reward)
            : undefined
        }
        on={on}
      />
    </Link>
  )
}

function Kpis({
  scoring,
  method,
  verifierModel,
  status,
  problem,
  result,
  results,
  live,
  tools,
  turns: liveTurns,
  llm,
}: {
  scoring: ScoreConfig
  /** One-line scoring method, shown under a continuous-score Reward. */
  method: string | null
  verifierModel: string | null
  status: ProblemStatus | null
  problem: ProblemDetail | null
  result: ProblemResult | undefined
  results: ProblemResult[] | undefined
  live: boolean
  tools: number | null
  turns: number | null
  llm: number | null
}) {
  const { t } = useTranslation()
  const stopped = status?.state === 'stopped'
  const graded = !live && !stopped && problem?.reward != null
  const accuracy = isAccuracy(scoring)
  const tests = problem?.tests ?? []
  const passed = tests.filter((test) => test.status === 'passed').length
  const seconds = secondsOf(problem)
  // Results without per-model call counts fall back to the
  // trace's llm span count; both count the same calls.
  const turns = live ? liveTurns : (turnsOf(result) ?? llm)
  const cost = problem?.cost_usd ?? null
  const costs = (results ?? []).map((one) => one.cost).filter((one): one is number => one != null)
  const turnCounts = (results ?? []).map(turnsOf).filter((one): one is number => one != null)
  const durations = (results ?? [])
    .map((one) => one.duration_seconds)
    .filter((one): one is number => one != null)
  const costMedian = live ? null : median(costs)
  const durationMedian = live ? null : median(durations)
  const turnMedian = live ? null : median(turnCounts)
  const cache = hitRate(problem?.tokens_cached, problem?.tokens_input)

  return (
    <div data-slot="statistic" className="overflow-hidden rounded-lg border bg-card">
      <dl className="-mt-px -ml-px grid grid-cols-[repeat(auto-fit,minmax(9rem,1fr))]">
        <StatItem
          label="Reward"
          value={
            graded ? (
              <>
                {accuracy ? problem.reward!.toFixed(2) : formatScore(scoring, problem.reward!)}
                {problem.raw_reward != null && problem.raw_reward !== problem.reward && (
                  <small className="ml-1 text-xs text-muted-foreground">
                    raw{' '}
                    {accuracy
                      ? problem.raw_reward.toFixed(2)
                      : formatScore(scoring, problem.raw_reward)}
                  </small>
                )}
              </>
            ) : (
              '—'
            )
          }
          sub={
            live
              ? t('runs.problemPage.liveNotScored')
              : stopped
                ? t('runs.problemPage.stoppedNotScored')
                : accuracy
                  ? problem
                    ? `tests ${passed} / ${tests.length} passed`
                    : 'tests – / – passed'
                  : [
                      method ?? t('runs.problemPage.range', { range: scoreRangeOf(scoring) }),
                      verifierModel &&
                        t('runs.problemPage.scoredBy', { model: modelShortOf(verifierModel) }),
                    ]
                      .filter(Boolean)
                      .join(', ')
          }
          extra={
            graded && accuracy && tests.length > 0 ? (
              <ShareBar good={passed / tests.length} bad={(tests.length - passed) / tests.length} />
            ) : graded && !accuracy ? (
              <ScoreMeter scoring={scoring} value={problem.reward!} />
            ) : undefined
          }
        />
        <StatItem
          label="Duration"
          value={seconds === null ? '—' : clock(seconds)}
          sub={
            live
              ? t('runs.problemPage.soFar')
              : stopped
                ? t('runs.problemPage.stopped')
                : 'wall clock'
          }
          extra={
            seconds !== null && durationMedian !== null ? (
              <MedianMeter value={seconds} median={durationMedian} format={clock} />
            ) : undefined
          }
        />
        <StatItem
          label="Cost"
          value={cost === null ? '—' : `$${cost.toFixed(3)}`}
          sub={
            cost !== null && turns
              ? `$${(cost / turns).toFixed(3)} / turn${live ? ` · ${t('runs.problemPage.soFar')}` : ''}`
              : '—'
          }
          extra={
            cost !== null && costMedian !== null ? (
              <MedianMeter value={cost} median={costMedian} format={costOf} />
            ) : undefined
          }
        />
        <StatItem
          label="Tokens"
          value={problem?.tokens_input == null ? '—' : compact(problem.tokens_input)}
          sub={`out ${problem?.tokens_output == null ? '—' : compact(problem.tokens_output)} · cache hit ${cache === null ? '—' : pct(cache)}`}
        />
        <StatItem
          label="Turns"
          value={turns ?? '—'}
          sub={`tool calls ${tools ?? '—'}${live ? ` · ${t('runs.problemPage.soFar')}` : ''}`}
          extra={
            turns != null && turnMedian !== null ? (
              <MedianMeter
                value={turns}
                median={turnMedian}
                format={(v) => String(Math.round(v))}
              />
            ) : undefined
          }
        />
      </dl>
    </div>
  )
}

function Overview({
  run,
  task,
  status,
  problem,
  live,
  preparing,
  trial,
  model,
  cause,
  definition,
  taskset,
}: {
  run: RunDetail
  task: string
  status: ProblemStatus
  problem: ReturnType<typeof useProblem>
  live: boolean
  // The trial is still setting up its environment, which on a task's first Run may include
  // building its image (`phase` `env` in the run's progress).
  preparing: boolean
  trial: string | null
  model: ReturnType<typeof traceModel> | null
  cause: string | null
  definition: ReturnType<typeof useTaskDefinition>
  taskset: string
}) {
  const { t } = useTranslation()
  const detail = problem.data ?? null
  const tests = detail?.tests ?? []
  const passed = tests.filter((test) => test.status === 'passed').length
  const turns = model ? model.ordered.filter((node) => node.kind === 'turn').length : 0
  const traceTo = (spanId: string) =>
    `${problemPath(run, task, 'trace')}?span=${encodeURIComponent(spanId)}`

  const trialPanel = (
    <TrialPanel
      run={run}
      problem={detail}
      taskset={taskset}
      isPending={problem.isPending}
      error={problem.error}
      live={live}
    />
  )
  const pair = (children: ReactNode) => (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(360px,1fr))] items-start gap-6">
      {children}
    </div>
  )

  return (
    <>
      {live && (
        <Alert tone="info">
          <AlertDescription className="inline-flex flex-wrap items-center gap-2 text-foreground">
            <StatusPill tone="primary">running</StatusPill>
            {preparing
              ? t('runs.problemPage.preparingNote')
              : t('runs.problemPage.liveNote', { turns, elapsed: clock(model?.total ?? 0) })}
          </AlertDescription>
        </Alert>
      )}
      {model && (
        <Timeline
          model={model}
          ending={endingOf(status, detail, model, live, turns, passed, cause)}
          traceTo={traceTo}
        />
      )}
      {pair(
        <>
          <ProblemPanel
            definition={definition.data ?? null}
            isPending={definition.isPending}
            runFailed={false}
            error={definition.error}
          />
          <div className="grid min-w-0 gap-6">
            {trialPanel}
            <ForkPanel
              experimentId={run.experiment_id}
              variantId={run.variant_id}
              runId={run.id}
              trial={trial}
              live={live}
              scoring={run.scoring}
            />
          </div>
        </>,
      )}
    </>
  )
}

/** One sentence on how this trial ended; times are measured from the trace origin. */
function endingOf(
  status: ProblemStatus,
  problem: ProblemDetail | null,
  model: ReturnType<typeof traceModel>,
  live: boolean,
  turns: number,
  passed: number,
  cause: string | null,
) {
  const tests = problem?.tests ?? []
  if (live) return i18n.t('runs.problemPage.endingLive', { turns })
  if (status.state === 'resolved')
    return i18n.t('runs.problemPage.endingResolved', { passed, total: tests.length })
  if (status.state === 'scored')
    return i18n.t('runs.problemPage.endingScored', { label: status.label })
  if (status.state === 'stopped')
    return i18n.t('runs.problemPage.endingStopped', { at: clock(model.total) })
  if (problem?.reward_hacking?.outcome === 'fail')
    return i18n.t('runs.problemPage.endingRewardCheck')
  const failedSpan = [...model.ordered].reverse().find((node) => node.ok === false)
  const at = clock((failedSpan ? failedSpan.start : model.start + model.total) - model.start)
  if (cause)
    return i18n.t('runs.problemPage.endingCause', {
      at,
      cause: CAUSE_LABEL[cause as AnalysisCause] ?? cause,
    })
  if (problem?.exception_type)
    return i18n.t('runs.problemPage.endingCause', { at, cause: problem.exception_type })
  return i18n.t('runs.problemPage.endingFailed', { count: tests.length - passed })
}
