import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import {
  isUnfinished,
  useRunCauses,
  useRunLog,
  useRunProgress,
  useRunResults,
  type ModelUsage,
  type ModelSegment,
  type ProblemResult,
  type RunDetail,
  type RunLog,
  type RunProgress,
  type RunSummary,
  type ScoreConfig,
} from '@/api/queries/runs'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { CodePanel } from '@/components/ui/code-panel'
import { Pagination, PaginationRange } from '@/components/ui/pagination'
import { SearchInput } from '@/components/ui/search-input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Statistic, StatisticItem } from '@/components/ui/statistic'
import { StatusPill } from '@/components/ui/status-pill'
import { Switch } from '@/components/ui/switch'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tag } from '@/components/ui/tag'
import { InfoTip } from '@/components/InfoTip'
import { useNow } from '@/hooks/useNow'
import i18n, { LANGUAGES } from '@/i18n'
import { cn } from '@/lib/utils'
import { Meter, RepeatPill } from '@/routes/experiments/ExperimentBars'
import { pct } from '@/routes/experiments/stats'
import { kindLabelOf } from '@/routes/fork/format'
import { forkResultOf } from '@/routes/fork/lineage'
import { Fold } from '@/routes/runs/components/Fold'
import { ModelUsagePanel } from '@/routes/runs/components/ModelUsagePanel'
import { Hint, PanelBox, Section } from '@/routes/runs/components/Section'
import { forkKey, useForkRows, type ForkRow } from '@/routes/runs/forkRows'
import {
  compact,
  durationMinutesAt,
  elapsedOf,
  hitRate,
  scorePointsOf,
  scorePointsTextOf,
  stageTimeOf,
  taskName,
  taskTotalOf,
} from '@/routes/runs/format'
import { isMultiModel, recordedModels, type ShareBasis } from '@/routes/runs/modelUsage'
import { ModelMixBar } from '@/routes/runs/components/ModelMixBar'
import { forkPath, problemPath } from '@/routes/runs/paths'
import { SCORE_STATUS_TONE } from '@/routes/runs/scoring'
import {
  clock,
  gradedStatus,
  liveStatus,
  median,
  STATE_LABEL,
  turnsOf,
  type ProblemState,
} from '@/routes/runs/problem/state'
import { causeLabelOf } from '@/routes/runs/repeatProblems'
import { RunCondition } from '@/routes/runs/RunCondition'
import { ScoreHead, ScoreMeter } from '@/routes/runs/components/ScoreParts'
import {
  formatScore,
  isAccuracy,
  SCORE_FILL,
  scorePositionOf,
  scoreRangeOf,
  type ScoreTone,
} from '@/routes/runs/scoring'

const mono = 'font-mono text-xs text-muted-foreground'
/**
 * Rows beyond this unfold with Show all; paging would break heatmap clicks and failure scanning.
 */
const CAP = 50

/** One problem row shared by the heatmap, table and segments. */
type Row = {
  task: string
  index: number
  trial: string
  state: ProblemState
  /** For runs not scored by pass rate, the reward in the dataset's unit, such as `reward 0.50`. */
  label: string
  /** Three-band color of `scored` rows. */
  tone: ScoreTone | null
  reward: number | null
  rawReward: number | null
  check: ProblemResult['reward_hacking']
  exceptionType: string | null
  cost: number | null
  llmCalls: number | null
  toolCalls: number | null
  modelUsage: ModelUsage[] | null
  modelOrder: ModelSegment[] | null
  /** Seconds from start to end; only in results of finished repeats. */
  seconds: number | null
}

const PILL_TONE: Record<ProblemState, 'good' | 'crit' | 'muted' | 'primary' | 'warn'> = {
  resolved: 'good',
  failed: 'crit',
  scored: 'muted',
  stopped: 'muted',
  running: 'primary',
  queued: 'warn',
  notrun: 'muted',
}
const HEAT: Record<ProblemState, string> = {
  resolved: 'bg-good',
  failed: 'bg-crit',
  scored: 'bg-subtle',
  stopped: 'bg-subtle',
  running: 'bg-primary',
  queued: 'border border-dashed border-input bg-panel-3',
  notrun: 'border border-dashed bg-panel-3',
}
const ORDER: Record<ProblemState, number> = {
  failed: 0,
  // Scored problems of runs not scored by pass rate,
  // reordered by reward ascending in the same place.
  scored: 0,
  stopped: 1,
  running: 2,
  queued: 3,
  notrun: 4,
  resolved: 5,
}
/** Causes outside the agent; the Why failed bar paints them yellow. */
const OUTSIDE = new Set(['provider_error', 'environment_error', 'harness_error'])

/** Label key of failures without a cause. */
const UNANALYZED = 'runs.repeatView.unanalyzed'

/**
 * The search in `lng`: the label the Why failed bar put there moves to the new language,
 * so its filter holds; anything else stays as typed.
 */
function relabelUnanalyzed(query: string, lng: string) {
  const needle = query.trim().toLowerCase()
  return LANGUAGES.some((other) => needle === i18n.t(UNANALYZED, { lng: other }).toLowerCase())
    ? i18n.t(UNANALYZED, { lng })
    : query
}

/**
 * Problem rows of one repeat, from progress while running and from scoring results once finished.
 * Tasks known only by name are queued while running and not run afterwards.
 */
function useRows(run: RunDetail) {
  const live = isUnfinished(run)
  const results = useRunResults(run.id, !live)
  const progress = useRunProgress(run.id, live)
  // Before progress or results arrive, or if they failed, do not invent queued or not run rows from the record.
  // Values already received stay on screen even if a refetch fails.
  const known = live ? progress.data !== undefined : results.data !== undefined
  const rows = useMemo(() => {
    if (!known) return []
    const found: Omit<Row, 'index'>[] = live
      ? (progress.data?.trials ?? []).map((trial) => ({
          task: trial.task,
          trial: trial.trial,
          ...liveStatus(trial, run.scoring),
          reward: trial.reward ?? null,
          rawReward: null,
          check: null,
          exceptionType: null,
          cost: null,
          llmCalls: null,
          toolCalls: null,
          modelUsage: null,
          modelOrder: null,
          seconds: null,
        }))
      : (results.data ?? []).map((problem) => ({
          task: problem.task,
          trial: problem.trial_name,
          ...gradedStatus(problem.reward, problem.resolved, run.scoring),
          reward: problem.reward ?? null,
          rawReward: problem.raw_reward ?? null,
          check: problem.reward_hacking ?? null,
          exceptionType: problem.exception_type ?? null,
          cost: problem.cost,
          llmCalls: turnsOf(problem),
          toolCalls: problem.tool_calls ?? null,
          modelUsage: problem.model_usage ?? null,
          modelOrder: problem.model_order ?? null,
          seconds: problem.duration_seconds ?? null,
        }))
    const names = run.task_names ?? []
    const order = new Map(names.map((name, index) => [taskName(name), index]))
    const seen = new Set(found.map((row) => taskName(row.task)))
    const absent = names
      .filter((name) => !seen.has(taskName(name)))
      .map((task) => ({
        task,
        trial: '',
        state: (live ? 'queued' : 'notrun') as ProblemState,
        label: STATE_LABEL[live ? 'queued' : 'notrun'],
        tone: null,
        reward: null,
        rawReward: null,
        check: null,
        exceptionType: null,
        cost: null,
        llmCalls: null,
        toolCalls: null,
        modelUsage: null,
        modelOrder: null,
        seconds: null,
      }))
    return [...found, ...absent].map((row, index) => ({
      ...row,
      index: order.get(taskName(row.task)) ?? names.length + index,
    }))
  }, [known, live, progress.data, results.data, run.task_names, run.scoring])
  const source = live ? progress : results
  return {
    rows,
    known,
    live,
    progress: progress.data ?? null,
    isPending: source.isLoading,
    error: source.error,
  }
}

/** One line saying a finished repeat's results are loading or could not be read. */
function unknownOf(isPending: boolean, error: Error | null) {
  return isPending
    ? i18n.t('runs.repeatView.problemsLoading')
    : i18n.t('runs.repeatView.problemsFailed', { message: error?.message ?? '' }).trim()
}

/** One repeat with per-problem results and failure causes; forks from it are not counted. */
export function RepeatView({
  run,
  forks,
  tasksetName,
}: {
  run: RunDetail
  forks: RunSummary[]
  tasksetName: string
}) {
  const { rows, known, live, progress, isPending, error } = useRows(run)
  const unknown = known ? '' : unknownOf(isPending, error)
  const [basis, setBasis] = useState<ShareBasis>('calls')
  const [query, setQuery] = useState('')
  useEffect(() => {
    const relabel = (lng: string) => setQuery((q) => relabelUnanalyzed(q, lng))
    i18n.on('languageChanged', relabel)
    return () => i18n.off('languageChanged', relabel)
  }, [])
  const [filter, setFilter] = useState<'all' | ProblemState>('all')
  const [picked, setPicked] = useState<number | null>(null)
  const [all, setAll] = useState(false)

  const pick = (row: Row) => {
    setPicked(row.index)
    setQuery('')
    setFilter('all')
    const scroll = () =>
      document
        .getElementById(`pr-${row.index}`)
        ?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    requestAnimationFrame(() => {
      if (document.getElementById(`pr-${row.index}`)) return scroll()
      // Rows past 50 are not drawn, so expand to bring the selected row on screen
      setAll(true)
      requestAnimationFrame(scroll)
    })
  }

  return (
    <>
      {live && <LiveNote run={run} progress={progress} />}
      <RepeatKpis run={run} rows={rows} known={known} progress={progress} />
      <StageStats run={run} />
      {(run.status === 'failed' || run.status === 'stopped') && (
        <EndNote run={run} rows={rows} known={known} />
      )}
      <RunCondition run={run} tasksetName={tasksetName} />
      {run.model_usage && isMultiModel(run.model_usage) && (
        <ModelUsagePanel usage={run.model_usage} basis={basis} onBasisChange={setBasis} />
      )}
      <div
        className="grid items-start gap-6"
        style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))' }}
      >
        {isAccuracy(run.scoring) ? (
          <>
            <HeatPanel
              rows={rows}
              isPending={isPending}
              unknown={unknown}
              picked={picked}
              onPick={pick}
            />
            <WhyFailed
              run={run}
              rows={rows}
              unknown={unknown}
              live={live}
              onPick={(text) => {
                setQuery(text)
                setFilter('failed')
              }}
            />
          </>
        ) : (
          // Continuous-score runs have no Why failed.
          <RewardProfile
            run={run}
            rows={rows}
            progress={progress}
            isPending={isPending}
            unknown={unknown}
            picked={picked}
            onPick={pick}
          />
        )}
      </div>
      <ProblemsSection
        run={run}
        rows={rows}
        known={known}
        forks={forks}
        live={live}
        isPending={isPending}
        error={error}
        basis={basis}
        query={query}
        filter={filter}
        picked={picked}
        all={all}
        onAll={setAll}
        onQuery={setQuery}
        onFilter={setFilter}
      />
      <LogFold
        key={run.status}
        runId={run.id}
        failed={run.status === 'failed'}
        live={isUnfinished(run)}
      />
    </>
  )
}

/**
 * Note for a running repeat; status and trial progress do not
 * finish together, so there are three texts (`sync_status`).
 * A queued repeat also says why its runner pod has not started, when the log reports a reason.
 */
function LiveNote({ run, progress }: { run: RunSummary; progress: RunProgress | null }) {
  const { t } = useTranslation()
  const queued = run.status === 'queued'
  // Before the runner Job or pod exists the log answers 404; the note then stays as it is.
  const { data: log } = useRunLog(run.id, queued, true)
  const waitingReason = queued ? log?.waiting_reason : null
  const graded =
    progress != null &&
    progress.total > 0 &&
    progress.trials.length === progress.total &&
    progress.trials.every((trial) => trial.phase === 'done')
  return (
    <Alert tone="info" aria-live="polite">
      <AlertDescription className="text-foreground">
        <span className="inline-flex flex-wrap items-center gap-2">
          <RepeatPill status={run.status} />
          <span>
            {run.status === 'queued'
              ? t('runs.repeatView.liveQueued')
              : graded
                ? t('runs.repeatView.liveGraded')
                : t('runs.repeatView.liveRunning')}
          </span>
        </span>
        {waitingReason && (
          <span className="mt-1 block">
            <span className="block break-words">
              {t('runs.repeatView.podWaiting', { reason: waitingReason })}
            </span>
            <span className="block text-muted-foreground">
              {t('runs.repeatView.podWaitingNext')}
            </span>
          </span>
        )}
      </AlertDescription>
    </Alert>
  )
}

/**
 * Score numerator of a running repeat: passing trials for pass rates, else the reward sum.
 * Same rule as the values the server records at the end (`resolved`, `reward_sum`).
 */
function livePointsOf(scoring: ScoreConfig, progress: RunProgress | null) {
  const done = (progress?.trials ?? []).filter(
    (trial) => trial.phase === 'done' && trial.reward != null,
  )
  if (!isAccuracy(scoring)) return done.reduce((sum, trial) => sum + (trial.reward ?? 0), 0)
  const threshold = scoring.pass_threshold
  return done.filter((trial) => threshold != null && (trial.reward ?? 0) >= threshold).length
}

/**
 * A running repeat's summary still has zero score and cost, so draw them from progress.
 * The denominator is all trials to run, so one early pass does not read as 100%.
 */
function RepeatKpis({
  run,
  rows,
  known,
  progress,
}: {
  run: RunSummary
  rows: Row[]
  /** Whether problem progress or results arrived. A running repeat without progress does not show Score as 0. */
  known: boolean
  progress: RunProgress | null
}) {
  const { t } = useTranslation()
  const now = useNow(run.status === 'running')
  const queued = run.status === 'queued'
  const running = run.status === 'running'
  const unfetched = running && !known
  const total = (running ? progress?.total : undefined) || taskTotalOf(run)
  const graded = running
    ? (progress?.trials ?? []).filter((trial) => trial.phase === 'done' && trial.reward != null)
        .length
    : run.done
  const points = running ? livePointsOf(run.scoring, progress) : scorePointsOf(run)
  const pointsText = running ? String(points) : scorePointsTextOf(run)
  const cost = running ? progress?.usage.cost_usd : run.cost_usd
  const input = running ? progress?.usage.tokens_input : run.tokens_input
  const output = running ? progress?.usage.tokens_output : run.tokens_output
  const cached = running ? progress?.usage.tokens_cached : run.tokens_cached
  const cache = hitRate(cached, input)
  const calls = rows.map((row) => row.llmCalls).filter((value): value is number => value != null)
  const turns = calls.length ? calls.reduce((sum, value) => sum + value, 0) : null
  const tools = run.tool_calls
  const finished = rows.filter(
    (row) => row.state === 'resolved' || row.state === 'failed' || row.state === 'scored',
  ).length
  // Same population as the Duration bar in the problem
  // detail: results of this repeat that recorded seconds.
  const taskSeconds = median(
    rows.map((row) => row.seconds).filter((value): value is number => value != null),
  )

  return (
    <Statistic>
      {isAccuracy(run.scoring) ? (
        <StatisticItem
          label="Score"
          value={queued || unfetched ? '—' : `${pointsText}/${total}`}
          sub={
            <>
              {queued
                ? t('runs.repeatView.queued')
                : unfetched
                  ? '—'
                  : `${pct(total ? points / total : 0)} · ${graded} graded`}
              <span aria-hidden className="mt-2 flex h-1 overflow-hidden rounded-full bg-panel-3">
                <i
                  className="bg-good"
                  style={{ width: `${total && !unfetched ? (points / total) * 100 : 0}%` }}
                />
                <i
                  className="bg-crit"
                  style={{
                    width: `${total && !unfetched ? ((graded - points) / total) * 100 : 0}%`,
                  }}
                />
              </span>
            </>
          }
        />
      ) : (
        <StatisticItem
          label={<ScoreHead scoring={run.scoring} method={run.scoring_method} />}
          value={queued || unfetched || !total ? '—' : formatScore(run.scoring, points / total)}
          sub={
            <>
              {queued
                ? t('runs.repeatView.queued')
                : unfetched
                  ? '—'
                  : `${graded} / ${total} tasks graded`}
              <ScoreMeter
                scoring={run.scoring}
                value={total && !unfetched ? points / total : null}
              />
            </>
          }
        />
      )}
      <StatisticItem
        label="Cost"
        value={cost == null ? '—' : `$${cost.toFixed(2)}`}
        sub={cost == null || !graded ? '—' : `$${(cost / Math.max(1, graded)).toFixed(3)} / task`}
      />
      <StatisticItem
        label="Tokens"
        value={input == null ? '—' : compact(input)}
        sub={`out ${output == null ? '—' : compact(output)} · cache hit ${cache === null ? '—' : pct(cache)}`}
      />
      <StatisticItem
        label="Duration"
        value={`${durationMinutesAt(run, now)}m`}
        sub={taskSeconds === null ? '—' : `${clock(taskSeconds)} / task (median)`}
      />
      <StatisticItem
        label="LLM calls"
        value={turns === null ? '—' : compact(turns)}
        sub={`tool calls ${tools == null ? '—' : compact(tools)} · ${
          turns === null || !finished ? '—' : (turns / finished).toFixed(1)
        } turns / task`}
      />
    </Statistic>
  )
}

/**
 * Stage times, Compactions and Reasoning tokens; filled in
 * after the run, since trial outputs do not exist before.
 */
function StageStats({ run }: { run: RunSummary }) {
  const { t } = useTranslation()
  const running = run.status === 'running'
  const live = isUnfinished(run)
  const { data } = useRunProgress(run.id, run.status !== 'queued', running)
  const now = useNow(running)
  const benchmark = stageTimeOf({
    startedAt: data?.benchmark_started_at,
    finishedAt: data?.benchmark_finished_at,
    running: running && !data?.judge_started_at,
    now,
  })
  const judge = stageTimeOf({
    startedAt: data?.judge_started_at,
    finishedAt: data?.judge_finished_at,
    running,
    now,
  })
  const pending = t('runs.repeatView.fillsWhenDone')
  const tokens = [
    ['in', run.tokens_input],
    ['out', run.tokens_output],
    ['rea', run.tokens_reasoning],
    ['cache', run.tokens_cached],
  ] as const
  return (
    <Statistic>
      <StatisticItem
        label="Benchmark time"
        value={
          run.status === 'queued' || !/^\d/.test(benchmark) ? (
            <span className="font-sans">
              {run.status === 'queued' ? t('runs.repeatView.notStarted') : benchmark}
            </span>
          ) : (
            benchmark
          )
        }
        sub={t('runs.repeatView.benchmarkSub')}
      />
      {/* Set only for runs whose judging ran inside the runner. */}
      {data?.judge_started_at && (
        <StatisticItem label="Judge time" value={judge} sub={t('runs.repeatView.judgeSub')} />
      )}
      <StatisticItem
        label="Compactions"
        value={live || run.compactions == null ? '—' : run.compactions}
        sub={
          live
            ? pending
            : run.compactions == null || !run.done
              ? '—'
              : `${(run.compactions / run.done).toFixed(2)} / problem`
        }
      />
      <StatisticItem
        label="Reasoning tokens"
        value={live || run.tokens_reasoning == null ? '—' : compact(run.tokens_reasoning)}
        sub={
          live
            ? pending
            : tokens
                .map(([name, value]) => `${name} ${value == null ? '—' : compact(value)}`)
                .join(' · ')
        }
      />
      {isUnfinished(run) && (
        <StatisticItem
          label="Elapsed"
          value={elapsedOf(run, now)}
          sub={t('runs.repeatView.inProgress')}
        />
      )}
    </Statistic>
  )
}

/**
 * Text keys for a runner the kubelet evicted (`Evicted: <message>`, `job_pod_exit_reason`): what
 * the user sees, and the operator step shown under Details. Null for any other ending. The kubelet
 * names disk as ephemeral storage or an emptyDir volume. Its messages for a pod, container or
 * emptyDir over its own limit say "limit" (`pkg/kubelet/eviction/helpers.go`); that limit is fixed
 * per runner (`ephemeral_storage` in `bench.start`), so more node disk does not lift it.
 */
function evictionTextOf(reason: string | null): { note: string; step: string } | null {
  if (reason !== 'Evicted' && !reason?.startsWith('Evicted:')) return null
  if (!/ephemeral|emptydir/i.test(reason))
    return { note: 'runs.repeatView.evicted', step: 'runs.repeatView.evictedStep' }
  return /limit/i.test(reason)
    ? { note: 'runs.repeatView.evictedDiskLimit', step: 'runs.repeatView.evictedDiskLimitStep' }
    : { note: 'runs.repeatView.evictedDisk', step: 'runs.repeatView.evictedDiskStep' }
}

function EndNote({ run, rows, known }: { run: RunDetail; rows: Row[]; known: boolean }) {
  const { t } = useTranslation()
  const left = known ? rows.filter((row) => row.state === 'notrun').length : '–'
  const total = taskTotalOf(run)
  if (run.status === 'stopped')
    return (
      <Alert tone="info">
        <AlertDescription className="text-foreground">
          {t('runs.repeatView.stoppedNote', { done: run.done, total, left })}
        </AlertDescription>
      </Alert>
    )
  const eviction = evictionTextOf(run.runner_exit_reason)
  return (
    <Alert tone="crit">
      <AlertTitle>{t('runs.repeatView.failedTitle')}</AlertTitle>
      <AlertDescription>
        {/* The eviction text says why, so the pointer to the Raw log is left out. */}
        {t(eviction ? 'runs.repeatView.failedCounts' : 'runs.repeatView.failedNote', {
          done: run.done,
          total,
          left,
        })}
        {eviction && (
          <>
            <p>{t(eviction.note)}</p>
            <details>
              <summary className="cursor-pointer">{t('runs.repeatView.evictedDetails')}</summary>
              <p className="mt-1">{t(eviction.step)}</p>
              <pre className="mt-1 font-mono text-xs break-words whitespace-pre-wrap">
                {run.runner_exit_reason}
              </pre>
            </details>
          </>
        )}
      </AlertDescription>
    </Alert>
  )
}

function HeatPanel({
  rows,
  isPending,
  unknown,
  picked,
  onPick,
}: {
  rows: Row[]
  isPending: boolean
  /** Why the results are missing, or an empty string once they arrived. */
  unknown: string
  picked: number | null
  onPick: (row: Row) => void
}) {
  const { t } = useTranslation()
  const sorted = [...rows].sort((a, b) => a.index - b.index)
  const count = (state: ProblemState) => rows.filter((row) => row.state === state).length
  const graded = count('resolved') + count('failed')
  return (
    <PanelBox
      title="Problem status"
      aside={unknown ? undefined : `${count('resolved')} / ${graded} resolved`}
    >
      {isPending ? (
        <Skeleton className="h-24" />
      ) : unknown ? (
        <Hint>{unknown}</Hint>
      ) : (
        <>
          <div
            role="group"
            aria-label={t('runs.repeatView.heatLabel')}
            className="grid grid-cols-[repeat(auto-fill,30px)] gap-1"
          >
            {sorted.map((row) => (
              <button
                key={row.task}
                type="button"
                title={`${taskName(row.task)} · ${STATE_LABEL[row.state]}`}
                aria-label={`${taskName(row.task)} ${STATE_LABEL[row.state]}`}
                onClick={() => onPick(row)}
                className={cn(
                  'size-[30px] rounded-[5px] hover:brightness-110',
                  HEAT[row.state],
                  picked === row.index && 'outline-2 outline-offset-1 outline-foreground',
                )}
              />
            ))}
          </div>
          <div className="mt-2.5 flex flex-wrap gap-3 text-[11.5px] text-muted-foreground">
            <Legend className="bg-good">Resolved {count('resolved')}</Legend>
            <Legend className="bg-crit">Failed {count('failed')}</Legend>
            {count('stopped') > 0 && (
              <Legend className="bg-subtle">Stopped {count('stopped')}</Legend>
            )}
            {count('running') > 0 && (
              <Legend className="bg-primary">Running {count('running')}</Legend>
            )}
            {count('queued') > 0 && (
              <Legend className={HEAT.queued}>Queued {count('queued')}</Legend>
            )}
            {count('notrun') > 0 && (
              <Legend className={HEAT.notrun}>Not run {count('notrun')}</Legend>
            )}
          </div>
        </>
      )}
    </PanelBox>
  )
}

/**
 * Problem status of a continuous-score run: bars by reward, height and color by range position.
 * Unscored tasks are dashed bars at the end; clicking a bar goes to that problem row.
 */
function RewardProfile({
  run,
  rows,
  progress,
  isPending,
  unknown,
  picked,
  onPick,
}: {
  run: RunSummary
  rows: Row[]
  progress: RunProgress | null
  isPending: boolean
  /** Text shown instead of bars while problem results are unknown, or an empty string. */
  unknown: string
  picked: number | null
  onPick: (row: Row) => void
}) {
  const { t } = useTranslation()
  const { scoring } = run
  const scored = (row: Row) => row.state === 'scored' && row.reward != null
  const sorted = [...rows].sort(
    (a, b) =>
      (scored(b) ? (b.reward ?? 0) : -Infinity) - (scored(a) ? (a.reward ?? 0) : -Infinity) ||
      a.index - b.index,
  )
  const count = (state: ProblemState) => rows.filter((row) => row.state === state).length
  const total = (run.status === 'running' ? progress?.total : undefined) || taskTotalOf(run)
  const points = run.status === 'running' ? livePointsOf(scoring, progress) : scorePointsOf(run)
  const aside =
    run.status === 'queued' || !total || unknown
      ? undefined
      : `Score ${formatScore(scoring, points / total)}`
  return (
    <PanelBox title="Problem status" aside={aside}>
      {isPending ? (
        <Skeleton className="h-24" />
      ) : unknown ? (
        <Hint>{unknown}</Hint>
      ) : (
        <>
          <div
            role="group"
            aria-label={t('runs.repeatView.rewardLabel')}
            className="flex h-24 items-end gap-1"
          >
            {sorted.map((row) => {
              const label = scored(row)
                ? `reward ${formatScore(scoring, row.reward ?? 0)}`
                : STATE_LABEL[row.state]
              return (
                <button
                  key={row.task}
                  type="button"
                  title={`${taskName(row.task)} · ${label}`}
                  aria-label={`${taskName(row.task)} ${label}`}
                  onClick={() => onPick(row)}
                  className={cn(
                    'min-w-0 flex-1 rounded-t-[2px] hover:brightness-110',
                    scored(row)
                      ? SCORE_FILL[row.tone ?? 'crit']
                      : 'border border-dashed border-input bg-panel-3',
                    picked === row.index && 'outline-2 outline-offset-1 outline-foreground',
                  )}
                  style={{
                    height: scored(row)
                      ? `${Math.max(3, scorePositionOf(scoring, row.reward ?? 0) * 100)}%`
                      : '100%',
                  }}
                />
              )
            })}
          </div>
          <div className="mt-1 flex justify-between text-[11px] text-muted-foreground">
            <span>{t('runs.repeatView.rewardHigh')}</span>
            <span>{t('runs.repeatView.rewardLow')}</span>
          </div>
          <div className="mt-2 flex flex-wrap gap-3 text-[11.5px] text-muted-foreground">
            <Legend className="bg-good">{t('runs.repeatView.rewardLegend')}</Legend>
            <span>
              {t('runs.repeatView.range', { range: scoreRangeOf(scoring) })}
              {scoring.reward_max == null &&
                t('runs.repeatView.rangeFull', { max: formatScore(scoring, scoring.bar_max) })}
            </span>
            {count('stopped') > 0 && (
              <Legend className="bg-subtle">Stopped {count('stopped')}</Legend>
            )}
            {count('running') > 0 && (
              <Legend className="bg-primary">Running {count('running')}</Legend>
            )}
            {count('queued') > 0 && (
              <Legend className={HEAT.queued}>Queued {count('queued')}</Legend>
            )}
            {count('notrun') > 0 && (
              <Legend className={HEAT.notrun}>Not run {count('notrun')}</Legend>
            )}
          </div>
        </>
      )}
    </PanelBox>
  )
}

function Legend({ className, children }: { className: string; children: React.ReactNode }) {
  return (
    <span>
      <i className={cn('mr-[5px] inline-block size-[9px] rounded-[2px] align-[-1px]', className)} />
      {children}
    </span>
  )
}

/**
 * Counts per failure cause: unclassified failures gray, causes
 * outside the agent yellow. Clicking a bar filters the table.
 */
function WhyFailed({
  run,
  rows,
  unknown,
  live,
  onPick,
}: {
  run: RunSummary
  rows: Row[]
  /** Why the results are missing, or an empty string once they arrived. */
  unknown: string
  live: boolean
  onPick: (text: string) => void
}) {
  const { t } = useTranslation()
  const { data: causes } = useRunCauses(run.id, live)
  const failed = rows.filter((row) => row.state === 'failed')
  const unanalyzed = failed.filter((row) => !causes?.[row.task])
  const counts = new Map<string, number>()
  for (const row of failed) {
    const cause = causes?.[row.task]
    if (cause) counts.set(cause, (counts.get(cause) ?? 0) + 1)
  }
  const total = failed.length
  // A failed run with no failed problems may have ended before its runner left any results.
  const { data: log } = useRunLog(run.id, run.status === 'failed' && total === 0)
  const bar = (label: string, n: number, fill: string, text: string) => (
    <button
      key={label}
      type="button"
      onClick={() => onPick(text)}
      className="grid w-full cursor-pointer grid-cols-[minmax(0,1.1fr)_2fr_32px] items-center gap-2.5 py-[5px] text-left text-[13px]"
    >
      <span className="truncate font-medium">{label}</span>
      <span className="relative h-1.5 rounded-full bg-muted">
        <i
          className={cn('absolute inset-y-0 left-0 rounded-full', fill)}
          style={{ width: `${(n / total) * 100}%` }}
        />
      </span>
      <span className="text-right font-mono text-xs whitespace-nowrap tabular-nums">{n}</span>
    </button>
  )
  // A run whose runner left no results also answers the results read with 404, so this comes
  // before `unknown`. The open Raw log shares this query, so `log` can be there with failed problems:
  // hence `total === 0`.
  const ended =
    total === 0 && log && (log.source === 'kept' || (log.source === 'pod' && log.exit_reason))
      ? log
      : null
  return (
    <PanelBox title="Why failed" aside={total ? `${total} failed problems` : undefined}>
      {ended ? (
        <RunnerEnded log={ended} />
      ) : unknown ? (
        <Hint>{unknown}</Hint>
      ) : total === 0 ? (
        <Hint>{t('runs.repeatView.noFailed')}</Hint>
      ) : (
        <>
          <div>
            {[...counts]
              .sort((a, b) => b[1] - a[1])
              .map(([cause, n]) =>
                bar(causeLabelOf(cause), n, OUTSIDE.has(cause) ? 'bg-warn' : 'bg-crit', cause),
              )}
            {unanalyzed.length > 0 &&
              bar(t(UNANALYZED), unanalyzed.length, 'bg-subtle', t(UNANALYZED))}
          </div>
          <Hint className="mt-2">{t('runs.repeatView.whyFailedHint')}</Hint>
        </>
      )}
    </PanelBox>
  )
}

function RunnerEnded({ log }: { log: RunLog }) {
  const { t } = useTranslation()
  const lastLine = log.content.trimEnd().split('\n').at(-1)
  return (
    <div className="grid gap-1.5">
      <Hint>{t('runs.repeatView.runnerEnded')}</Hint>
      {log.exit_reason && <p className="font-mono text-xs break-words">{log.exit_reason}</p>}
      {lastLine && <p className="font-mono text-xs break-words">{lastLine}</p>}
    </div>
  )
}

type MixFilter = 'all' | 'one' | 'many'

function ProblemsSection({
  run,
  rows,
  known,
  forks,
  live,
  isPending,
  error,
  basis,
  query,
  filter,
  picked,
  all,
  onAll,
  onQuery,
  onFilter,
}: {
  run: RunDetail
  rows: Row[]
  known: boolean
  forks: RunSummary[]
  live: boolean
  isPending: boolean
  error: Error | null
  basis: ShareBasis
  query: string
  filter: 'all' | ProblemState
  picked: number | null
  all: boolean
  onAll: (value: boolean) => void
  onQuery: (value: string) => void
  onFilter: (value: 'all' | ProblemState) => void
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { data: causes } = useRunCauses(run.id, live)
  const forkRows = useForkRows(forks)
  const mine = rows.some((row) => forkRows.has(forkKey(run.id, row.task)))
  const forkCount = rows.reduce(
    (sum, row) => sum + (forkRows.get(forkKey(run.id, row.task))?.length ?? 0),
    0,
  )
  const [originalOnly, setOriginalOnly] = useState(false)
  const [mix, setMix] = useState<MixFilter>('all')
  const multi = isMultiModel(run.model_usage)
  const models = recordedModels(run.model_usage)
  const count = (state: ProblemState) => rows.filter((row) => row.state === state).length
  // Continuous-score runs show the reward once in the status pill and have no Cause column.
  const accuracy = isAccuracy(run.scoring)
  const columns = (accuracy ? 8 : 6) + (multi ? 1 : 0)
  // Baseline of the Duration bar: the longest time
  // among all problems of this repeat before filtering.
  const longest = Math.max(1, ...rows.map((row) => row.seconds ?? 0))

  const needle = query.trim().toLowerCase()
  const shown = rows
    .filter((row) => {
      if (!multi || mix === 'all') return true
      const n = recordedModels(row.modelUsage).length
      return mix === 'one' ? n === 1 : n > 1
    })
    .filter((row) => filter === 'all' || row.state === filter)
    .filter((row) => {
      if (!needle) return true
      const cause = causes?.[row.task]
      if (needle === t(UNANALYZED).toLowerCase()) return row.state === 'failed' && !cause
      return (
        row.task.toLowerCase().includes(needle) ||
        (cause ?? '').includes(needle) ||
        (cause ? causeLabelOf(cause) : '').includes(needle)
      )
    })
    .sort(
      (a, b) =>
        ORDER[a.state] - ORDER[b.state] ||
        (accuracy ? 0 : (a.reward ?? 0) - (b.reward ?? 0)) ||
        (b.seconds ?? 0) - (a.seconds ?? 0) ||
        a.index - b.index,
    )
  const visible = all ? shown : shown.slice(0, CAP)

  const segments = (
    [
      ['all', 'All', rows.length],
      ['resolved', 'Resolved', count('resolved')],
      ['failed', 'Failed', count('failed')],
      ['stopped', 'Stopped', count('stopped')],
      ['running', 'Running', count('running')],
      ['queued', 'Queued', count('queued')],
      ['notrun', 'Not run', count('notrun')],
    ] as const
  ).filter(([key, , n]) =>
    accuracy
      ? n > 0 || key === 'all' || key === 'resolved' || key === 'failed'
      : key === 'all' || (n > 0 && key !== 'resolved' && key !== 'failed'),
  )

  const controls = (
    <div className="flex flex-wrap items-center gap-2">
      <Segmented
        size="sm"
        aria-label="Status filter"
        value={filter}
        onValueChange={(value) => onFilter(value as 'all' | ProblemState)}
      >
        {segments.map(([key, label, n]) => (
          <SegmentedItem key={key} value={key}>
            {label} ({known ? n : '–'})
          </SegmentedItem>
        ))}
      </Segmented>
      {mine && (
        <label className="inline-flex items-center gap-2 text-xs">
          <Switch
            checked={originalOnly}
            onCheckedChange={setOriginalOnly}
            aria-label={t('runs.repeatView.originalOnly')}
          />
          {t('runs.repeatView.originalOnly')}{' '}
          <span className="text-muted-foreground">fork {forkCount}</span>
        </label>
      )}
      {multi && (
        <Select value={mix} onValueChange={(value) => setMix(value as MixFilter)}>
          <SelectTrigger size="sm" aria-label={t('runs.repeatView.mixLabel')} className="w-auto">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t('runs.repeatView.mixAll')}</SelectItem>
            <SelectItem value="one">{t('runs.repeatView.mixOne')}</SelectItem>
            <SelectItem value="many">{t('runs.repeatView.mixMany')}</SelectItem>
          </SelectContent>
        </Select>
      )}
      <SearchInput
        className="w-[180px]"
        placeholder="Search problems"
        title={t('runs.repeatView.searchTitle')}
        aria-label={t('runs.repeatView.searchLabel')}
        value={query}
        onChange={(event) => onQuery(event.target.value)}
        onClear={() => onQuery('')}
      />
    </div>
  )

  const open = (row: Row) => {
    if (row.state === 'queued' || row.state === 'notrun') return
    void navigate(problemPath(run, row.task))
  }

  return (
    <Section title="Problems" right={controls}>
      {isPending ? (
        <Skeleton className="h-40" />
      ) : rows.length === 0 ? (
        <p className="rounded-lg border bg-card px-4 py-6 text-center text-[13px] text-muted-foreground">
          {error
            ? error.message
            : live
              ? t('runs.repeatView.noTrials')
              : t('runs.repeatView.noProblems')}
        </p>
      ) : (
        <Table
          data-region="table-dense"
          footer={
            shown.length > CAP && (
              <Pagination>
                <PaginationRange>
                  {all ? (
                    <>
                      Showing all <b>{shown.length}</b>
                    </>
                  ) : (
                    <>
                      Showing first <b>{CAP}</b> of {shown.length}
                    </>
                  )}
                </PaginationRange>
                <Button variant="secondary" size="sm" onClick={() => onAll(!all)}>
                  {all ? `Show first ${CAP}` : `Show all ${shown.length}`}
                </Button>
              </Pagination>
            )
          }
        >
          <TableHeader>
            <TableRow>
              <TableHead>Task</TableHead>
              <TableHead>Status</TableHead>
              {accuracy && <TableHead className="text-right">Reward</TableHead>}
              {accuracy && (
                <TableHead>
                  <span className="inline-flex items-center gap-1">
                    Cause
                    <InfoTip text={t('runs.repeatView.causeHint')} />
                  </span>
                </TableHead>
              )}
              {multi && <TableHead>Models</TableHead>}
              <TableHead>Duration</TableHead>
              <TableHead className="text-right">Cost</TableHead>
              <TableHead className="text-right">Turns</TableHead>
              <TableHead className="text-right">Tool calls</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {visible.length === 0 ? (
              <TableRow>
                <TableCell colSpan={columns} className="text-center text-muted-foreground">
                  {t('runs.repeatView.noMatch')}
                </TableCell>
              </TableRow>
            ) : (
              visible.map((row) => {
                const cause = causes?.[row.task]
                const ran = row.state !== 'queued' && row.state !== 'notrun'
                return [
                  <TableRow
                    key={row.task}
                    id={`pr-${row.index}`}
                    data-state={picked === row.index ? 'selected' : undefined}
                    className={ran ? 'cursor-pointer' : 'text-muted-foreground'}
                    onClick={() => open(row)}
                  >
                    <TableCell>
                      <span className={mono}>{taskName(row.task)}</span>
                    </TableCell>
                    <TableCell>
                      <StatusPill
                        tone={row.tone ? SCORE_STATUS_TONE[row.tone] : PILL_TONE[row.state]}
                      >
                        {row.label}
                      </StatusPill>
                      {!accuracy &&
                        row.state === 'scored' &&
                        row.rawReward != null &&
                        row.rawReward !== row.reward && (
                          <div className="text-xs text-muted-foreground">
                            raw {formatScore(run.scoring, row.rawReward)}
                          </div>
                        )}
                      {row.check?.outcome === 'fail' && (
                        <div className="text-xs text-warn">reward check: fail</div>
                      )}
                    </TableCell>
                    {accuracy && (
                      <TableCell className="text-right font-mono tabular-nums">
                        {row.reward == null || row.state === 'stopped'
                          ? '–'
                          : row.reward.toFixed(2)}
                        {row.rawReward != null && row.rawReward !== row.reward && (
                          <div className="text-xs text-muted-foreground">
                            raw {row.rawReward.toFixed(2)}
                          </div>
                        )}
                      </TableCell>
                    )}
                    {accuracy && (
                      <TableCell>
                        <span className="inline-flex flex-wrap items-center gap-1">
                          {/* Recorded exceptions show on hovering the cause. */}
                          {cause ? (
                            <Tag title={row.exceptionType ?? undefined}>{causeLabelOf(cause)}</Tag>
                          ) : (
                            row.state === 'failed' && (
                              <span
                                title={row.exceptionType ?? undefined}
                                className="text-xs text-muted-foreground"
                              >
                                {t(UNANALYZED)}
                              </span>
                            )
                          )}
                        </span>
                      </TableCell>
                    )}
                    {multi && (
                      <TableCell>
                        <ModelMixBar
                          models={models}
                          usage={row.modelUsage}
                          order={row.modelOrder}
                          basis={basis}
                        />
                      </TableCell>
                    )}
                    <TableCell>
                      <span className="inline-flex items-center gap-2 whitespace-nowrap">
                        {row.seconds != null ? (
                          <Meter value={row.seconds / longest} tone="subtle" width={64} />
                        ) : null}
                        <span className="font-mono text-xs tabular-nums">
                          {row.seconds != null ? clock(row.seconds) : '–'}
                        </span>
                      </span>
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {row.cost == null ? '–' : `$${row.cost.toFixed(3)}`}
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {row.llmCalls ?? '–'}
                    </TableCell>
                    <TableCell className="text-right font-mono tabular-nums">
                      {row.toolCalls ?? '–'}
                    </TableCell>
                  </TableRow>,
                  ...(originalOnly ? [] : (forkRows.get(forkKey(run.id, row.task)) ?? [])).map(
                    (fork) => (
                      <ForkSubRow
                        key={fork.fork.id}
                        row={fork}
                        task={taskName(row.task)}
                        scoring={run.scoring}
                        multi={multi}
                      />
                    ),
                  ),
                ]
              })
            )}
          </TableBody>
        </Table>
      )}
      <Hint className="mt-2">
        {accuracy ? t('runs.repeatView.orderAccuracy') : t('runs.repeatView.orderReward')}
        {t('runs.repeatView.tableHint')}
      </Hint>
    </Section>
  )
}

/** Fork duration down to seconds, so short forks do not read as 0m. */
function forkTimeOf(fork: RunSummary) {
  if (!fork.started_at || !fork.finished_at) return '–'
  return stageTimeOf({
    startedAt: fork.started_at,
    finishedAt: fork.finished_at,
    running: false,
    now: 0,
  })
}

function ForkSubRow({
  row,
  task,
  scoring,
  multi,
}: {
  row: ForkRow
  task: string
  scoring: ScoreConfig
  multi: boolean
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { fork, rollout, depth } = row
  const step = rollout.forked_from?.step_id
  const status = forkResultOf(rollout, scoring)
  const accuracy = isAccuracy(scoring)
  const { data: results } = useRunResults(
    fork.id,
    rollout.status === 'completed' || rollout.status === 'failed',
  )
  const turns = turnsOf(results?.[0])
  return (
    <TableRow
      className="cursor-pointer bg-primary-weak"
      onClick={() => void navigate(forkPath(fork.experiment_id, fork.id))}
    >
      <TableCell>
        <span className="inline-flex flex-wrap items-center gap-1.5">
          <span className="text-muted-foreground" style={{ paddingLeft: `${(depth - 1) * 18}px` }}>
            └
          </span>
          <span className="font-mono text-xs text-muted-foreground">{task}</span>
          <Tag color="violet">fork</Tag>
          <span className="text-xs text-muted-foreground">
            {step != null && `${t('runs.repeatView.forkStep', { step })} · `}
            {kindLabelOf(rollout.edit_kind)}
          </span>
        </span>
      </TableCell>
      <TableCell>
        <StatusPill tone={status.tone}>{status.label}</StatusPill>
      </TableCell>
      {accuracy && (
        <TableCell className="text-right font-mono tabular-nums">
          {rollout.reward == null ? '–' : rollout.reward.toFixed(2)}
        </TableCell>
      )}
      {accuracy && <TableCell>{rollout.failure && <Tag>{rollout.failure.kind}</Tag>}</TableCell>}
      {multi && <TableCell />}
      <TableCell className="text-xs text-muted-foreground">{forkTimeOf(fork)}</TableCell>
      <TableCell className="text-right font-mono tabular-nums">
        ${fork.cost_usd.toFixed(3)}
      </TableCell>
      <TableCell className="text-right font-mono tabular-nums">{turns ?? '–'}</TableCell>
      <TableCell className="text-right font-mono tabular-nums">{fork.tool_calls ?? '–'}</TableCell>
    </TableRow>
  )
}

/** The raw log, read only once opened. A failed repeat starts open: its log is the first clue. */
function LogFold({ runId, failed, live }: { runId: string; failed: boolean; live: boolean }) {
  return (
    <Fold className="rounded-lg" defaultOpen={failed} title="Raw log · harness · infra layer">
      <LogBody runId={runId} live={live} />
    </Fold>
  )
}

const LOG_TONE = {
  error: 'text-(--code-error)',
  warn: 'text-[oklch(0.84_0.09_75)]',
  plain: '',
}

function logToneOf(line: string): keyof typeof LOG_TONE {
  if (/\[error\]|FAILED|Traceback|Error:|error {2}/.test(line)) return 'error'
  return /\[warn\]/.test(line) ? 'warn' : 'plain'
}

const LOG_SOURCE_HINT: Record<NonNullable<RunLog['source']>, string> = {
  stored: 'runs.repeatView.logStored',
  pod: 'runs.repeatView.logPod',
  kept: 'runs.repeatView.logKept',
}

function LogLines({ content, title }: { content: string; title?: string }) {
  return (
    <CodePanel className="max-h-95 overflow-auto" title={title}>
      {content.split('\n').map((line, index) => (
        <span key={index} className={LOG_TONE[logToneOf(line)]}>
          {line}
          {'\n'}
        </span>
      ))}
    </CodePanel>
  )
}

function LogBody({ runId, live }: { runId: string; live: boolean }) {
  const { t } = useTranslation()
  const { data, isPending, error } = useRunLog(runId, true, live)
  const source = data?.source
  return (
    <div className="grid gap-2">
      <Hint>
        {t('runs.repeatView.logIntro')}
        {source &&
          !data?.waiting_reason &&
          (source !== 'kept' || data?.content) &&
          ` ${t(LOG_SOURCE_HINT[source])}`}
      </Hint>
      {isPending ? (
        <Skeleton className="h-40" />
      ) : !data ? (
        <Hint>{error?.message}</Hint>
      ) : (
        <>
          {/* A failed re-read of a running repeat keeps the lines already read on screen. */}
          {error && <Hint>{t('runs.repeatView.logStale', { message: error.message })}</Hint>}
          {data.exit_reason && (
            <Hint>{t('runs.repeatView.logExitReason', { reason: data.exit_reason })}</Hint>
          )}
          {data.waiting_reason ? (
            <Hint>{t('runs.repeatView.podWaiting', { reason: data.waiting_reason })}</Hint>
          ) : data.source === 'kept' ? (
            data.content && <LogLines content={data.content} />
          ) : data.content || data.source || !data.runner_output ? (
            <LogLines content={data.content} />
          ) : (
            <Hint>{t('runs.repeatView.logNoFile')}</Hint>
          )}
          {data.runner_output && (
            <>
              <Hint>{t('runs.repeatView.runnerOutput')}</Hint>
              <LogLines content={data.runner_output} title="runner-output.log" />
            </>
          )}
        </>
      )}
    </div>
  )
}
