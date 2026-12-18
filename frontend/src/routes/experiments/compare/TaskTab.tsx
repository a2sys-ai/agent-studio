import { ChevronDown, ChevronRight, CircleDashed, TriangleAlert } from 'lucide-react'
import { Fragment, useState } from 'react'
import { useTranslation } from 'react-i18next'

import type { components } from '@/api/generated'
import type { CompareResult, CompareTaskCell } from '@/api/queries/insights'
import { Tooltip } from '@/components/Tooltip'
import i18n from '@/i18n'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import { TextLink } from '@/components/ui/link'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tag, type TagColor } from '@/components/ui/tag'
import { cn } from '@/lib/utils'
import { AttachedSelect } from '@/routes/experiments/AttachedSelect'
import { H2, MetricDelta, Muted, PointsDelta } from '@/routes/experiments/compare/parts'
import { SUB } from '@/routes/experiments/compare/labels'
import {
  countedOf,
  groupNameOf,
  type CompareSetup,
  type TaskFilter,
} from '@/routes/experiments/compare/selection'
import type { Variant } from '@/routes/experiments/stats'
import { METRIC_TEXT } from '@/routes/experiments/compare/labels'
import { successPointsText, type TrialMetric } from '@/routes/insights/compare/format'
import { ProblemPill } from '@/routes/runs/problem/parts'
import { gradedStatus } from '@/routes/runs/problem/state'
import {
  continuousScoringOf,
  formatScore,
  scoreToneOf,
  type ScoreTone,
} from '@/routes/runs/scoring'
import type { ScoreConfig } from '@/api/queries/runs'
import { TraceComparePanel, type TraceCompareSide } from '@/routes/trace/TraceComparePanel'

type Metric = 'success' | Exclude<TrialMetric, 'input_per_call'>
type TaskTrial = components['schemas']['TaskTrial']
type Pick = { group: number; trial: TaskTrial }

const METRIC_LABEL: Record<Metric, string> = {
  success: 'Success / attempts',
  cost_usd: 'Avg cost per task',
  tokens_input: 'Input tokens',
  tokens_output: 'Output tokens',
  cache_hit_rate: 'Cache hit rate',
  tool_calls: 'Tool calls',
  llm_calls: 'LLM calls',
}
const MODE_HELP: Record<TaskFilter, string> = {
  get all() {
    return i18n.t('experiments.taskTab.allHelp')
  },
  get runs() {
    return i18n.t('experiments.taskTab.runsHelp')
  },
  get repeats() {
    return i18n.t('experiments.taskTab.repeatsHelp')
  },
}

/**
 * By task. Picks a metric, shows per-tool bars for Tool calls, and expands a row to pick trials
 * and compare their traces.
 */
export function TaskTab({
  setup,
  compared,
  base,
  experimentId,
  experimentNames,
  result,
  taskFilter: mode,
  onTaskFilter,
  picksReset,
}: {
  setup: CompareSetup
  compared: Variant[]
  base: Variant | null
  experimentId: string
  experimentNames: Map<string, string>
  result: CompareResult | undefined
  /** Task filter. Compare holds it because saved reports keep it */
  taskFilter: TaskFilter
  onTaskFilter: (filter: TaskFilter) => void
  /** Grows each time Edit runs is saved, and clears the picked trials */
  picksReset: number
}) {
  const { t } = useTranslation()
  const [metric, setMetric] = useState<Metric>('success')
  const [openState, setOpen] = useState<string | null>(null)
  const [pickState, setPicks] = useState<Pick[]>([])
  const [tracing, setTracing] = useState(false)
  // Changing the groups or the repeats added through Edit runs clears the expanded row and picks.
  // This render is already empty, so nothing points at a trial that is gone.
  const groupsKey =
    compared
      .map((variant) => `${variant.id}:${countedOf(setup, variant).map((run) => run.id)}`)
      .join('|') + `#${picksReset}`
  const [pickedFor, setPickedFor] = useState(groupsKey)
  const stale = pickedFor !== groupsKey
  if (stale) {
    setPickedFor(groupsKey)
    setOpen(null)
    setPicks([])
    setTracing(false)
  }
  const open = stale ? null : openState
  const picks = stale ? [] : pickState

  if (compared.length === 0)
    return (
      <>
        <H2 title="By task" small="0 runs" />
        <Empty>
          <EmptyTitle>{t('experiments.taskTab.empty')}</EmptyTitle>
        </Empty>
      </>
    )
  // A continuous-score comparison shows every task without the Task filter, and each cell is the
  // mean score over repeats.
  const scoring = continuousScoringOf(compared.flatMap((variant) => variant.repeats))
  const groups = result?.groups.length === compared.length ? result : undefined
  const rows = (groups?.tasks ?? []).filter((row) => row.in_scope)
  // Before the comparison arrives the task count is unknown. Do not show 0.
  const countOf = (filter: (row: (typeof rows)[number]) => boolean) =>
    groups ? rows.filter(filter).length : '–'
  const baseIndex = base ? compared.indexOf(base) : -1
  const ratios = (row: (typeof rows)[number]) =>
    row.cells.map((cell) => (cell && cell.planned ? cell.success_rate : null))
  const differsRuns = (row: (typeof rows)[number]) => {
    const values = ratios(row).filter((v) => v !== null)
    return values.length > 1 && Math.max(...values) !== Math.min(...values)
  }
  const differsRepeats = (row: (typeof rows)[number]) =>
    ratios(row).some((v) => v !== null && v > 0 && v < 1)
  const regress = (row: (typeof rows)[number]) => {
    if (baseIndex < 0) return 0
    const values = ratios(row)
    const b = values[baseIndex] ?? 0
    return Math.max(0, ...values.filter((_, i) => i !== baseIndex).map((v) => b - (v ?? 0)))
  }
  const spread = (row: (typeof rows)[number]) => {
    const values = ratios(row).filter((v) => v !== null)
    return values.length ? Math.max(...values) - Math.min(...values) : 0
  }
  const absDelta = (row: (typeof rows)[number]) => {
    if (baseIndex < 0 || metric === 'success') return 0
    const b = row.cells[baseIndex]?.metrics[metric]?.value
    return Math.max(
      0,
      ...row.cells.map((cell, i) => {
        const v = cell?.metrics[metric]?.value
        return i === baseIndex || v === null || v === undefined || b === null || b === undefined
          ? 0
          : Math.abs(v - b)
      }),
    )
  }
  const shown = rows
    .filter((row) =>
      metric !== 'success' || mode === 'all' || scoring
        ? true
        : mode === 'runs'
          ? differsRuns(row)
          : differsRepeats(row),
    )
    .sort((a, b) =>
      metric === 'success'
        ? regress(b) - regress(a) || spread(b) - spread(a)
        : absDelta(b) - absDelta(a),
    )
  const hint =
    metric === 'success'
      ? scoring
        ? t('experiments.taskTab.scoreHint', { mode: MODE_HELP.all })
        : t('experiments.taskTab.successHint', { mode: MODE_HELP[mode] })
      : metric === 'tool_calls'
        ? t('experiments.taskTab.toolCallsHint')
        : t('experiments.taskTab.metricHint')
  const toggleOpen = (task: string) => {
    setOpen((now) => (now === task ? null : task))
    setPicks([])
  }
  const togglePick = (group: number, trial: TaskTrial) =>
    setPicks((now) => {
      const same = (p: Pick) => p.group === group && p.trial.trial_name === trial.trial_name
      if (now.some(same)) return now.filter((p) => !same(p))
      return now.length < 2 ? [...now, { group, trial }] : now
    })
  // Follows column order, so a picked Baseline goes left; within one Run, repeats keep their order.
  const sides = [...picks]
    .map((pick) => ({ ...pick, n: repeatOf(compared[pick.group], pick.trial) }))
    .sort((a, b) => a.group - b.group || a.n - b.n)
    .map(({ group, trial, n }): TraceCompareSide => ({
      runId: trial.run_id,
      runName: `#${n} · ${trial.trial_name}`,
      trial: { ...trial, scoring: runScoringOf(compared[group], trial) },
      tag: group === baseIndex ? 'Baseline' : undefined,
      highlighted: group === baseIndex,
      name: groupNameOf(setup, compared[group]),
    }))

  return (
    <>
      <H2 title="By task" small={`${compared.length} runs`} />
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <AttachedSelect
          label="Metric"
          id="cmp-metric"
          value={metric}
          onChange={(value) => setMetric(value as Metric)}
          options={(Object.keys(METRIC_LABEL) as Metric[]).map((key) => ({
            value: key,
            label: key === 'success' && scoring ? 'Score' : METRIC_LABEL[key],
          }))}
        />
        {metric === 'success' && !scoring && (
          <Segmented
            aria-label="Task filter"
            value={mode}
            onValueChange={(v) => onTaskFilter(v as TaskFilter)}
          >
            <SegmentedItem value="all">All tasks ({countOf(() => true)})</SegmentedItem>
            <SegmentedItem value="runs">
              Different across runs ({countOf(differsRuns)})
            </SegmentedItem>
            <SegmentedItem value="repeats">
              Different across repeats ({countOf(differsRepeats)})
            </SegmentedItem>
          </Segmented>
        )}
      </div>
      <p className={`${SUB} mb-2`}>
        {hint}
        {metric === 'success' && (
          <>
            {' '}
            <TriangleAlert aria-hidden className="inline size-3 align-[-2px]" />{' '}
            {t('experiments.taskTab.exceptionsLegend')}{' '}
            <CircleDashed aria-hidden className="inline size-3 align-[-2px]" />{' '}
            {t('experiments.taskTab.ungradedLegend')}
          </>
        )}{' '}
        {t('experiments.taskTab.expandHint')}
      </p>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="sticky left-0 z-[1] whitespace-normal">Task</TableHead>
            {compared.map((variant, index) => (
              <TableHead
                key={variant.id}
                className="whitespace-normal"
                style={{ minWidth: metric === 'tool_calls' ? 240 : 140 }}
              >
                <span className="inline-flex flex-wrap items-center gap-1">
                  {groupNameOf(setup, variant)}
                  {index === baseIndex && <Tag>Baseline</Tag>}
                  {variant.repeats[0].experiment_id !== experimentId && (
                    <Tag>
                      {experimentNames.get(variant.repeats[0].experiment_id) ?? 'Experiment'}
                    </Tag>
                  )}
                </span>
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {!groups && (
            <TableRow>
              <TableCell colSpan={compared.length + 1}>
                <Muted>{t('experiments.taskTab.aggregating')}</Muted>
              </TableCell>
            </TableRow>
          )}
          {groups && shown.length === 0 && (
            <TableRow>
              <TableCell colSpan={compared.length + 1}>
                <Muted>{t('experiments.taskTab.noTasks')}</Muted>
              </TableCell>
            </TableRow>
          )}
          {groups &&
            shown.map((row) => {
              const scale = metric === 'tool_calls' ? toolScaleOf(row.cells) : null
              return (
                <Fragment key={row.task}>
                  <TableRow>
                    <TableCell className="sticky left-0 z-[1] min-w-24 bg-card py-2 align-top whitespace-normal">
                      <TextLink
                        href="#"
                        role="button"
                        aria-expanded={open === row.task}
                        onClick={(event) => {
                          event.preventDefault()
                          toggleOpen(row.task)
                        }}
                        // A link styled as a button: <a> does not click on Space, so this does it
                        onKeyDown={(event) => {
                          if (event.key !== ' ') return
                          event.preventDefault()
                          toggleOpen(row.task)
                        }}
                      >
                        {open === row.task ? (
                          <ChevronDown aria-hidden className="size-3.5" />
                        ) : (
                          <ChevronRight aria-hidden className="size-3.5" />
                        )}
                        <span className="font-mono text-xs text-foreground">{row.task}</span>
                      </TextLink>
                      {metric !== 'success' && (
                        <div className="mt-1 ml-[18px] flex flex-wrap gap-1">
                          {row.cells.map((cell, i) => (
                            <SuccessTag key={i} cell={cell} scoring={scoring} />
                          ))}
                        </div>
                      )}
                    </TableCell>
                    {row.cells.map((cell, i) => (
                      <TableCell key={i} className="py-2 align-top">
                        {groups.groups[i].withheld.length ? (
                          <span className="text-xs text-warn">Withheld</span>
                        ) : (
                          <TaskValue
                            scoring={scoring}
                            cell={cell}
                            base={i === baseIndex || baseIndex < 0 ? null : row.cells[baseIndex]}
                            metric={metric}
                            scale={scale}
                          />
                        )}
                      </TableCell>
                    ))}
                  </TableRow>
                  {open === row.task && (
                    <>
                      <TableRow className="bg-panel-2 hover:bg-panel-2">
                        <TableCell className="sticky left-0 z-[1] max-w-[220px] bg-panel-2 align-top whitespace-normal">
                          <Muted>{t('experiments.taskTab.pickTwo')}</Muted>
                        </TableCell>
                        {row.cells.map((cell, i) => (
                          <TableCell key={i} className="align-top">
                            <TrialList
                              variant={compared[i]}
                              name={groupNameOf(setup, compared[i])}
                              trials={cell?.trials ?? []}
                              picks={picks}
                              group={i}
                              onToggle={togglePick}
                            />
                          </TableCell>
                        ))}
                      </TableRow>
                      <TableRow className="bg-panel-2 hover:bg-panel-2">
                        <TableCell colSpan={compared.length + 1}>
                          <div className="sticky left-3 flex w-fit items-center gap-2">
                            <Button
                              size="sm"
                              disabled={picks.length < 2}
                              onClick={() => setTracing(true)}
                            >
                              Compare traces
                            </Button>
                            <Muted>
                              {picks.length >= 2
                                ? t('experiments.taskTab.compareReady')
                                : t('experiments.taskTab.compareNotReady', {
                                    picked: picks.length,
                                  })}
                            </Muted>
                          </div>
                        </TableCell>
                      </TableRow>
                    </>
                  )}
                </Fragment>
              )
            })}
        </TableBody>
      </Table>
      {tracing && open && sides.length === 2 && (
        <TraceComparePanel
          task={open}
          sides={[sides[0], sides[1]]}
          onClose={() => setTracing(false)}
        />
      )}
    </>
  )
}

const SCORE_TAG: Record<ScoreTone, TagColor> = { good: 'green', part: 'amber', crit: 'red' }

/**
 * Result of a task cell: resolved over attempts (as the backend counts them), or for a continuous
 * score the mean score with a three-step tone.
 */
function SuccessTag({
  cell,
  scoring,
}: {
  cell: CompareTaskCell | null
  scoring: ScoreConfig | null
}) {
  if (scoring)
    return !cell || !cell.planned ? (
      <Tag>–</Tag>
    ) : (
      <Tag color={SCORE_TAG[scoreToneOf(scoring, cell.success_rate)]}>
        {formatScore(scoring, cell.success_rate)}
      </Tag>
    )
  if (!cell || !cell.planned) return <Tag>0/0</Tag>
  const color: TagColor =
    cell.success_rate >= 1 ? 'green' : cell.success_rate <= 0 ? 'red' : 'amber'
  return (
    <Tag color={color}>
      {successPointsText(cell.success_rate * cell.planned)}/{cell.planned}
    </Tag>
  )
}

function TaskValue({
  scoring,
  cell,
  base,
  metric,
  scale,
}: {
  scoring: ScoreConfig | null
  cell: CompareTaskCell | null
  base: CompareTaskCell | null
  metric: Metric
  scale: Map<string, number> | null
}) {
  const { t } = useTranslation()
  if (!cell) return <Muted>{t('experiments.taskTab.notPlanned')}</Muted>
  if (metric === 'success')
    return (
      <>
        <SuccessTag cell={cell} scoring={scoring} />
        {cell.success_delta !== null && cell.success_delta !== undefined && (
          <PointsDelta value={cell.success_delta} scoring={scoring} />
        )}
        {cell.exceptions > 0 && (
          <Tooltip label={t('experiments.taskTab.exceptions', { count: cell.exceptions })}>
            <span
              tabIndex={0}
              role="img"
              aria-label={t('experiments.taskTab.exceptions', { count: cell.exceptions })}
              className={`${SUB} ml-1.5 inline-flex items-center gap-0.5 align-middle`}
            >
              <TriangleAlert aria-hidden className="size-3" />
              {cell.exceptions}
            </span>
          </Tooltip>
        )}
        {cell.ungraded > 0 && (
          <Tooltip label={t('experiments.taskTab.ungraded', { count: cell.ungraded })}>
            <span
              tabIndex={0}
              role="img"
              aria-label={t('experiments.taskTab.ungraded', { count: cell.ungraded })}
              className={`${SUB} ml-1.5 inline-flex items-center gap-0.5 align-middle`}
            >
              <CircleDashed aria-hidden className="size-3" />
              {cell.ungraded}
            </span>
          </Tooltip>
        )}
      </>
    )
  const value = cell.metrics[metric]
  if (!value || value.value === null || value.value === undefined)
    return (
      <>
        <Muted title={t('experiments.taskTab.noValue')}>
          {metric === 'llm_calls' ? 'Not recorded' : '–'}
        </Muted>
        <div className={SUB}>
          {t('experiments.taskTab.observed', {
            observed: value?.observed ?? 0,
            planned: cell.planned,
          })}
        </div>
      </>
    )
  const baseValue = base?.metrics[metric]?.value
  return (
    <>
      <span className="font-mono text-xs">{METRIC_TEXT[metric].value(value.value)}</span>
      {baseValue !== null && baseValue !== undefined && (
        <MetricDelta metric={metric} value={value.value - baseValue} />
      )}
      <div className={SUB}>
        {t('experiments.taskTab.observed', { observed: value.observed, planned: cell.planned })}
      </div>
      {scale && <ToolNames cell={cell} scale={scale} />}
    </>
  )
}

function TrialList({
  variant,
  name,
  trials,
  picks,
  group,
  onToggle,
}: {
  variant: Variant
  name: string
  trials: TaskTrial[]
  picks: Pick[]
  group: number
  onToggle: (group: number, trial: TaskTrial) => void
}) {
  const { t } = useTranslation()
  if (trials.length === 0) return <Muted>{t('experiments.taskTab.noTrials')}</Muted>
  const full = picks.length >= 2
  return (
    <div role="group" className="divide-y overflow-hidden rounded-md border bg-card">
      {trials.map((trial) => {
        const on = picks.some((p) => p.group === group && p.trial.trial_name === trial.trial_name)
        const blocked = full && !on
        const id = `cmp-pk-${group}-${trial.trial_name}`
        const n = repeatOf(variant, trial)
        return (
          <div
            key={trial.trial_name}
            data-state={on ? 'selected' : undefined}
            className={cn('flex items-center gap-2 px-2.5 py-1.5', on && 'bg-primary-weak/60')}
          >
            <Checkbox
              id={id}
              checked={on}
              disabled={blocked}
              onCheckedChange={() => onToggle(group, trial)}
            />
            <label
              htmlFor={id}
              className={cn(
                'block max-w-[260px] min-w-0 flex-1',
                blocked ? 'cursor-not-allowed text-muted-foreground' : 'cursor-pointer',
              )}
              title={blocked ? t('experiments.taskTab.pickFull') : undefined}
            >
              <span className="block truncate text-[13px]">
                {name} #{n}
              </span>
              <span className="block font-mono text-xs text-muted-foreground">
                {trial.trial_name}
              </span>
            </label>
            <TrialPill trial={trial} scoring={runScoringOf(variant, trial)} />
          </div>
        )
      })}
    </div>
  )
}

/**
 * Trial result pill, written with `gradedStatus` like the Problem screen, so a continuous score
 * shows the reward with a three-step tone.
 */
function TrialPill({ trial, scoring }: { trial: TaskTrial; scoring: ScoreConfig }) {
  const status = gradedStatus(trial.reward, trial.resolved, scoring)
  return <ProblemPill state={status.state} label={status.label} tone={status.tone} />
}

/**
 * Scoring of the repeat behind a trial. Repeats share one dataset, so it falls back to the group's
 * first repeat.
 */
function runScoringOf(variant: Variant, trial: TaskTrial) {
  return (variant.repeats.find((run) => run.id === trial.run_id) ?? variant.repeats[0]).scoring
}

/** 1-based number of the repeat behind a trial, in the order the Run's repeats were created. */
function repeatOf(variant: Variant, trial: TaskTrial) {
  return variant.repeats.findIndex((run) => run.id === trial.run_id) + 1
}

/** Tool names in a row with each one's largest value, where its bars end in every group. */
function toolScaleOf(cells: (CompareTaskCell | null)[]) {
  const scale = new Map<string, number>()
  for (const tool of cells.flatMap((cell) => cell?.tool_names ?? [])) {
    scale.set(tool.name, Math.max(scale.get(tool.name) ?? 0, tool.value))
  }
  return new Map([...scale].sort(([, a], [, b]) => b - a))
}

/** Calls per trial by tool name, under a Tool calls cell. */
function ToolNames({ cell, scale }: { cell: CompareTaskCell; scale: Map<string, number> }) {
  const { t } = useTranslation()
  if (!cell.tool_names_observed)
    return (
      <div className={`${SUB} mt-1.5`} title={t('experiments.taskTab.toolNamesNotRecordedTip')}>
        {t('experiments.taskTab.toolNamesNotRecorded')}
      </div>
    )
  if (scale.size === 0)
    return <div className={`${SUB} mt-1.5`}>{t('experiments.taskTab.noToolCalls')}</div>
  const values = new Map(cell.tool_names.map((tool) => [tool.name, tool.value]))
  return (
    <div className="mt-1.5 grid w-[200px] gap-[3px] text-[11px]">
      {[...scale].map(([name, max]) => {
        const value = values.get(name) ?? 0
        return (
          <div key={name} className="grid grid-cols-[minmax(0,1fr)_56px_32px] items-center gap-1.5">
            <span className="truncate font-mono" title={name}>
              {name}
            </span>
            <span className="h-1.5 rounded-full bg-panel-3">
              <span
                className="block h-full rounded-full bg-primary"
                style={{ width: `${max ? (value / max) * 100 : 0}%` }}
              />
            </span>
            <span className="text-right font-mono">{value.toFixed(1)}</span>
          </div>
        )
      })}
    </div>
  )
}
