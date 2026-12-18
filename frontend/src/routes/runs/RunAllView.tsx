import { Check, Ellipsis, Minus, X } from 'lucide-react'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate } from 'react-router'

import { useRun, type RunDetail, type RunSummary, type ScoreConfig } from '@/api/queries/runs'
import { RouterTextLink } from '@/components/RouterTextLink'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { Statistic, StatisticItem } from '@/components/ui/statistic'
import { StatusPill } from '@/components/ui/status-pill'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { useNow } from '@/hooks/useNow'
import { cn } from '@/lib/utils'
import { Meter, RepeatPill } from '@/routes/experiments/ExperimentBars'
import { mean, pct, sd, startedOf } from '@/routes/experiments/stats'
import { Hint, PanelBox, Section } from '@/routes/runs/components/Section'
import {
  compact,
  durationMinutes,
  durationMinutesAt,
  hitRate,
  scoreRatioOf,
  taskName,
  taskTotalOf,
} from '@/routes/runs/format'
import { problemPath, repeatPath } from '@/routes/runs/paths'
import { STATE_LABEL, type ProblemState } from '@/routes/runs/problem/state'
import { causeLabelOf, useRepeatProblems } from '@/routes/runs/repeatProblems'
import { RunCondition } from '@/routes/runs/RunCondition'
import { ScoreHead } from '@/routes/runs/components/ScoreParts'
import { TableExportButton } from '@/routes/runs/components/TableExportButton'
import {
  formatScore,
  formatScoreCell,
  formatScoreSpread,
  isAccuracy,
  SCORE_PILL,
  scorePositionOf,
  scoreToneOf,
} from '@/routes/runs/scoring'

const mono = 'font-mono text-xs text-muted-foreground'

const DOT: Record<RunSummary['status'], string> = {
  completed: 'bg-good',
  running: 'bg-primary',
  queued: 'bg-warn',
  failed: 'bg-crit',
  stopped: 'bg-subtle',
}

/** Status dot of a repeat; the repeat tabs and the Success rate column use the same colors. */
export function RepeatDot({ status }: { status: RunSummary['status'] }) {
  return <span aria-hidden className={cn('inline-block size-1.5 rounded-full', DOT[status])} />
}

const MARK: Record<ProblemState, React.ReactNode> = {
  resolved: <Check aria-hidden strokeWidth={2.5} className="size-3.5" />,
  failed: <X aria-hidden strokeWidth={2.5} className="size-3.5" />,
  stopped: (
    <svg viewBox="0 0 24 24" aria-hidden className="size-3.5">
      <rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor" />
    </svg>
  ),
  running: <Ellipsis aria-hidden strokeWidth={2.5} className="size-3.5" />,
  // Cells of runs not scored by pass rate write the reward as text and skip this table.
  scored: null,
  queued: null,
  notrun: <Minus aria-hidden strokeWidth={2.5} className="size-3.5" />,
}

/**
 * Background and text color of result cells; light versions of the repeat heatmap's status colors.
 */
const MARK_TONE: Record<ProblemState, string> = {
  resolved: 'bg-good-weak text-good',
  failed: 'bg-crit-weak text-crit',
  scored: 'bg-panel-3 text-subtle',
  stopped: 'bg-panel-3 text-subtle',
  running: 'bg-primary-weak text-primary',
  queued: 'border border-dashed border-input bg-panel-3 text-subtle',
  notrun: 'border border-dashed bg-panel-3 text-subtle',
}

type Kind = 'flaky' | 'failed' | 'none' | 'solved'
type Mode = 'all' | Exclude<Kind, 'none'>
const ORDER: Record<Kind, number> = { flaky: 0, failed: 1, none: 2, solved: 3 }
const EXPORT_SCOPE: Record<Mode, string> = {
  all: '',
  flaky: 'flaky ',
  failed: 'always failed ',
  solved: 'always solved ',
}

/** The export button's name says which rows the file gets: "Export the 2 flaky tasks as …". */
function exportName(mode: Mode, count: number) {
  const which = mode === 'all' && count !== 1 ? 'all' : 'the'
  return `Export ${which} ${count} ${EXPORT_SCOPE[mode]}task${count === 1 ? '' : 's'} as Excel (.xlsx)`
}

const KIND_TONE: Record<Kind, 'good' | 'crit' | 'warn' | 'muted'> = {
  flaky: 'warn',
  failed: 'crit',
  none: 'muted',
  solved: 'good',
}
const FINISHED: ProblemState[] = ['resolved', 'failed', 'scored', 'stopped']

function kindOf(solved: number, finished: number): Kind {
  if (finished === 0) return 'none'
  if (solved === finished) return 'solved'
  if (solved === 0) return 'failed'
  return 'flaky'
}

/** The whole Run, aggregating finished repeats only; forks are not repeats and are not included. */
export function RunAllView({
  repeats,
  detail,
  tasksetName,
}: {
  repeats: RunSummary[]
  detail: RunDetail | null
  tasksetName: string
}) {
  const { t } = useTranslation()
  const done = repeats.filter((run) => run.status === 'completed')
  const rates = done.map(scoreRatioOf)
  const minutes = done.map(durationMinutes).filter((value): value is number => value !== null)
  const input = done.reduce((sum, run) => sum + (run.tokens_input ?? 0), 0)
  const cached = done.reduce((sum, run) => sum + (run.tokens_cached ?? 0), 0)
  const cache = hitRate(cached, input)
  const running = repeats.filter(
    (run) => run.status === 'running' || run.status === 'queued',
  ).length
  const failed = repeats.filter((run) => run.status === 'failed' || run.status === 'stopped').length
  const total = repeats.reduce((sum, run) => sum + run.cost_usd, 0)
  // Repeats share their conditions, so there is one dataset.
  const scoring = (detail ?? repeats[0])?.scoring
  const accuracy = !scoring || isAccuracy(scoring)
  const value = (rate: number) => (accuracy || !scoring ? pct(rate) : formatScore(scoring, rate))

  return (
    <>
      <Statistic>
        <StatisticItem
          label={
            accuracy || !scoring ? (
              'Success rate'
            ) : (
              <ScoreHead scoring={scoring} method={(detail ?? repeats[0]).scoring_method} />
            )
          }
          value={
            <>
              {done.length ? value(mean(rates)) : '—'}
              {done.length > 1 && (
                <>
                  {' '}
                  <small className="text-xs text-muted-foreground">
                    ±{' '}
                    {accuracy || !scoring
                      ? (sd(rates) * 100).toFixed(1)
                      : formatScoreSpread(scoring, sd(rates))}
                  </small>
                </>
              )}
            </>
          }
          sub={
            <>
              {done.length} of {repeats.length} repeats finished
              <span className="mt-2 flex flex-wrap items-center gap-2">
                <span className="inline-flex gap-1">
                  {repeats.map((run) => (
                    <RepeatDot key={run.id} status={run.status} />
                  ))}
                </span>
                <span>
                  {done.length > 1
                    ? `min ${value(Math.min(...rates))} · max ${value(Math.max(...rates))}`
                    : t('runs.allView.perRepeat')}
                </span>
              </span>
            </>
          }
        />
        <StatisticItem
          label="Cost / repeat"
          value={done.length ? `$${mean(done.map((run) => run.cost_usd)).toFixed(2)}` : '—'}
          sub={`total $${total.toFixed(2)}`}
        />
        <StatisticItem
          label="Tokens / repeat"
          value={done.length ? compact(input / done.length) : '—'}
          sub={`cache hit ${cache === null ? '—' : pct(cache)}`}
        />
        <StatisticItem
          label="Duration / repeat"
          value={minutes.length ? `${Math.round(mean(minutes))}m` : '—'}
          sub={`${running} running · ${failed} failed`}
        />
      </Statistic>
      {detail && <RunCondition run={detail} tasksetName={tasksetName} />}
      <PanelBox title="Repeats" aside={t('runs.allView.sameCondition', { count: repeats.length })}>
        <RepeatsTable repeats={repeats} scoring={accuracy ? null : (scoring ?? null)} />
      </PanelBox>
      <Matrix repeats={repeats} detail={detail} scoring={accuracy ? null : (scoring ?? null)} />
    </>
  )
}

/**
 * Repeats table. `scoring` is given only for runs not scored
 * by pass rate, and Score then uses the dataset's unit.
 */
function RepeatsTable({
  repeats,
  scoring,
}: {
  repeats: RunSummary[]
  scoring: ScoreConfig | null
}) {
  const navigate = useNavigate()
  const now = useNow(repeats.some((run) => run.status === 'running'))
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>#</TableHead>
          <TableHead>Status</TableHead>
          <TableHead className="text-right">Score</TableHead>
          <TableHead>{scoring ? '' : 'Success'}</TableHead>
          <TableHead className="text-right">Cost</TableHead>
          <TableHead className="text-right">Duration</TableHead>
          <TableHead>Started</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {repeats.map((run, index) => {
          const queued = run.status === 'queued'
          const rate = scoreRatioOf(run)
          const minutes = durationMinutesAt(run, now)
          return (
            <TableRow
              key={run.id}
              className="cursor-pointer"
              onClick={() => void navigate(repeatPath(run.experiment_id, run.variant_id, run.id))}
            >
              <TableCell>
                <span className={mono}>#{index + 1}</span>
              </TableCell>
              <TableCell>
                <RepeatPill
                  status={run.status}
                  progress={
                    run.status === 'running' ? run.done / Math.max(1, taskTotalOf(run)) : undefined
                  }
                />
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">
                {queued
                  ? '–'
                  : scoring
                    ? formatScore(scoring, rate)
                    : `${run.resolved}/${taskTotalOf(run)}`}
              </TableCell>
              <TableCell>
                <span className="inline-flex items-center gap-2">
                  {!queued && (
                    <Meter
                      value={scoring ? scorePositionOf(scoring, rate) : rate}
                      tone="good"
                      width={80}
                    />
                  )}
                  {!scoring && (
                    <span className="font-mono text-xs tabular-nums">
                      {queued ? '–' : pct(rate)}
                    </span>
                  )}
                </span>
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">
                ${run.cost_usd.toFixed(2)}
              </TableCell>
              <TableCell className="text-right font-mono tabular-nums">{minutes}m</TableCell>
              <TableCell>
                <time className={mono}>{startedOf(run)}</time>
              </TableCell>
            </TableRow>
          )
        })}
      </TableBody>
    </Table>
  )
}

/**
 * Problems × repeats. Queued repeats have nothing yet and are left out; unstable tasks come first.
 */
function Matrix({
  repeats,
  detail,
  scoring,
}: {
  repeats: RunSummary[]
  detail: RunDetail | null
  /**
   * Score settings for runs not scored by pass rate; cells
   * are rewards and the right columns are Score and Spread.
   */
  scoring: ScoreConfig | null
}) {
  const { t } = useTranslation()
  const [mode, setMode] = useState<Mode>('all')
  const numbered = repeats.map((run, index) => ({ run, number: index + 1 }))
  const cols = numbered.filter(({ run }) => run.status !== 'queued')
  const problems = useRepeatProblems(cols.map(({ run }) => run))
  // RunPage reads the detail with the same key. Here only pending or failed matters.
  const detailQuery = useRun(repeats[0].id, { poll: false })
  // With a detail already received, a refetch failure is ignored and the received value is drawn.
  const failed =
    problems.find((problem) => problem.error)?.error ?? (detail === null ? detailQuery.error : null)
  // If the detail's task list or a repeat's results were not received, do not draw not run cells or count 0.
  const unknown = failed
    ? t('runs.allView.problemsFailed', { message: failed.message })
    : detail === null && detailQuery.isPending
      ? t('runs.allView.problemsLoading')
      : problems.some((problem) => problem.isPending)
        ? t('runs.allView.problemsLoading')
        : ''

  const rows = useMemo(() => {
    const names = (detail?.task_names ?? []).map(taskName)
    for (const problem of problems)
      for (const name of problem.states.keys()) if (!names.includes(name)) names.push(name)
    return names.map((task, index) => {
      const cells = cols.map(({ run }, column) => {
        const known = problems[column].states.get(task)
        const state: ProblemState = known ?? (run.status === 'running' ? 'queued' : 'notrun')
        const reward = problems[column].rewards.get(task) ?? null
        return { run, state, reward, cause: problems[column].causes[task] }
      })
      const fin = cells.filter((cell) => FINISHED.includes(cell.state))
      const solved = fin.filter((cell) => cell.state === 'resolved').length
      const kind = kindOf(solved, fin.length)
      const rewards = fin.map((cell) => cell.reward).filter((one): one is number => one != null)
      const average = rewards.length ? mean(rewards) : null
      const spread = rewards.length > 1 ? sd(rewards) : null
      const causes = new Map<string, number>()
      for (const cell of fin)
        if (cell.state === 'failed' && cell.cause)
          causes.set(cell.cause, (causes.get(cell.cause) ?? 0) + 1)
      const unanalyzed = fin.filter((cell) => cell.state === 'failed' && !cell.cause).length
      return {
        task,
        index,
        cells,
        solved,
        finished: fin.length,
        kind,
        causes,
        unanalyzed,
        average,
        spread,
      }
    })
  }, [cols, problems, detail])

  const count = (kind: Kind) => rows.filter((row) => row.kind === kind).length
  // For runs not scored by pass rate, tasks whose reward varies
  // most across repeats come first, without filters like Flaky.
  const shown = scoring
    ? [...rows].sort(
        (a, b) =>
          (b.spread ?? -1) - (a.spread ?? -1) ||
          (a.average ?? 0) - (b.average ?? 0) ||
          a.index - b.index,
      )
    : rows
        .filter((row) => mode === 'all' || row.kind === mode)
        .sort((a, b) => ORDER[a.kind] - ORDER[b.kind] || a.index - b.index)

  const countText = (n: number) => (unknown ? '–' : n)
  const segments: [Mode, string][] = [
    ['all', `All (${countText(rows.length)})`],
    ['flaky', `Flaky (${countText(count('flaky'))})`],
    ['failed', `Always failed (${countText(count('failed'))})`],
    ['solved', `Always solved (${countText(count('solved'))})`],
  ]

  return (
    <Section
      title="Problems × repeats"
      aside={t('runs.allView.matrixAside')}
      right={
        // Below sm the tabs fold onto two lines so the icon-only button keeps their line.
        <div className="flex flex-wrap items-center gap-2 max-sm:flex-nowrap max-sm:items-start">
          {!scoring && (
            <Segmented
              size="sm"
              aria-label="Task filter"
              value={mode}
              onValueChange={(value) => setMode(value as Mode)}
              className="max-sm:h-auto max-sm:min-w-0 max-sm:flex-wrap"
            >
              {segments.map(([value, label]) => (
                <SegmentedItem key={value} value={value} className="max-sm:h-6">
                  {label}
                </SegmentedItem>
              ))}
            </Segmented>
          )}
          {cols.length > 0 && (
            <TableExportButton
              name={exportName(scoring ? 'all' : mode, shown.length)}
              // The file has this table, then the Repeats table. It keeps the rows of the chosen
              // Task filter (continuous scores have none) and writes Started in the viewer's zone.
              path={`/api/run-variants/${repeats[0].variant_id}/problems.xlsx?${new URLSearchParams(
                {
                  ...(scoring ? {} : { task_filter: mode }),
                  tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
                },
              )}`}
            />
          )}
        </div>
      }
    >
      {cols.length === 0 ? (
        <Empty>
          <EmptyTitle>{t('runs.allView.noFinished')}</EmptyTitle>
        </Empty>
      ) : (
        <Table data-region="table-dense">
          <TableHeader>
            <TableRow>
              <TableHead>Task</TableHead>
              {cols.map(({ run, number }) => (
                <TableHead key={run.id}>
                  <RouterTextLink
                    className="font-mono"
                    to={repeatPath(run.experiment_id, run.variant_id, run.id)}
                  >
                    #{number}
                  </RouterTextLink>
                </TableHead>
              ))}
              <TableHead className="text-right">{scoring ? 'Score' : 'Solved'}</TableHead>
              {scoring ? (
                <TableHead className="text-right">Spread (SD)</TableHead>
              ) : (
                <TableHead>Failure causes</TableHead>
              )}
            </TableRow>
          </TableHeader>
          <TableBody>
            {unknown || shown.length === 0 ? (
              <TableRow>
                <TableCell colSpan={cols.length + 3} className="text-center text-muted-foreground">
                  {unknown || t('runs.allView.noTasks')}
                </TableCell>
              </TableRow>
            ) : (
              shown.map((row) => (
                <TableRow key={row.task}>
                  <TableCell>
                    <span className={mono}>{row.task}</span>
                  </TableCell>
                  {row.cells.map((cell, column) => {
                    const scored = scoring && cell.reward != null
                    const label = `#${cols[column].number} ${
                      scored
                        ? `reward ${formatScore(scoring, cell.reward!)}`
                        : STATE_LABEL[cell.state]
                    }`
                    return (
                      <TableCell key={cell.run.id}>
                        <Link
                          to={problemPath(
                            cell.run,
                            problems[column].tasks.get(row.task) ?? row.task,
                          )}
                          title={cell.cause ? `${label} · ${causeLabelOf(cell.cause)}` : label}
                          aria-label={label}
                          className={cn(
                            'inline-grid h-[22px] min-w-[22px] place-items-center rounded-[5px] px-1 hover:outline-2 hover:outline-foreground',
                            scored
                              ? SCORE_PILL[scoreToneOf(scoring, cell.reward!)]
                              : MARK_TONE[cell.state],
                          )}
                        >
                          {scored ? (
                            <span className="font-mono text-[11px] tabular-nums">
                              {formatScoreCell(scoring, cell.reward!)}
                            </span>
                          ) : (
                            MARK[cell.state]
                          )}
                        </Link>
                      </TableCell>
                    )
                  })}
                  {scoring ? (
                    <>
                      <TableCell numeric className="font-mono text-xs">
                        {row.average == null ? '–' : formatScore(scoring, row.average)}
                      </TableCell>
                      <TableCell numeric className="font-mono text-xs">
                        {row.spread == null ? '–' : formatScoreSpread(scoring, row.spread)}
                      </TableCell>
                    </>
                  ) : (
                    <TableCell numeric>
                      <StatusPill tone={KIND_TONE[row.kind]}>
                        {row.solved}/{row.finished}
                      </StatusPill>
                    </TableCell>
                  )}
                  {!scoring && (
                    <TableCell className="text-xs text-muted-foreground">
                      {[
                        ...[...row.causes].map(
                          ([cause, n]) => causeLabelOf(cause) + (n > 1 ? ` ×${n}` : ''),
                        ),
                        ...(row.unanalyzed
                          ? [
                              `${t('runs.allView.unanalyzed')}${row.unanalyzed > 1 ? ` ×${row.unanalyzed}` : ''}`,
                            ]
                          : []),
                      ].join(', ')}
                    </TableCell>
                  )}
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      )}
      <Hint className="mt-2">
        {scoring ? t('runs.allView.hintScored') : t('runs.allView.hintPassFail')}
      </Hint>
    </Section>
  )
}
