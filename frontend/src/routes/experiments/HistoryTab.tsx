import { ChevronDownIcon, ChevronRightIcon } from 'lucide-react'
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate, useSearchParams } from 'react-router'

import {
  runtimeOf,
  useAgentCommits,
  useAgents,
  useRuntimes,
  type Agent,
} from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import { useRun, useRuns, type RunSummary } from '@/api/queries/runs'
import { useTaskSetNames } from '@/api/queries/taskSets'
import { Tooltip } from '@/components/Tooltip'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { TextLink } from '@/components/ui/link'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { asUtcDate } from '@/lib/date'
import {
  costOf,
  durationOf,
  scorePointsTextOf,
  scoreRatioOf,
  taskTotalOf,
} from '@/routes/runs/format'
import {
  benchmarkRunsOf,
  mean,
  modelShortOf,
  pct,
  repeatNumberOf,
  sd,
  startedOf,
  startOf,
  stampOf,
  tasksetKeyOf,
  shortTasksetLabel,
  tasksetLabelOf,
  tasksetsOf,
  variantLabelOf,
  variantsOf,
  versionOf,
  type Variant,
} from '@/routes/experiments/stats'
import { AttachedSelect } from '@/routes/experiments/AttachedSelect'
import { loadFailure } from '@/routes/workflows/format'
import { pathOfRun } from '@/routes/runs/paths'
import type { ScoreConfig } from '@/api/queries/runs'
import { ScoreHead } from '@/routes/runs/components/ScoreParts'
import { formatScore, formatScoreDelta, formatScoreSpread, isAccuracy } from '@/routes/runs/scoring'

/** Radix Select does not accept an empty string as a value. */
const ALL = '__all__'
const SUB = 'text-xs text-muted-foreground'
const META = 'font-mono text-xs text-muted-foreground'
/** Number of models drawn as lines; the chart has five colors. */
const COLORS = 5
/**
 * One color per drawn model, first by taskset order so a model keeps its color across filters.
 * Only a model whose color is already taken gets one of the remaining colors.
 */
function colorsOf(models: string[], drawn: string[]) {
  const slots = new Map<string, number>()
  const used = new Set<number>()
  for (const model of drawn) {
    const slot = models.indexOf(model) % COLORS
    if (used.has(slot)) continue
    slots.set(model, slot)
    used.add(slot)
  }
  for (const model of drawn) {
    if (slots.has(model)) continue
    const slot = [...Array(COLORS).keys()].find((i) => !used.has(i))!
    slots.set(model, slot)
    used.add(slot)
  }
  return new Map([...slots].map(([model, slot]) => [model, `var(--chart-${slot + 1})`]))
}
/**
 * Repeat dots of models without a line; borrowing a line color would pair them with another model.
 */
const NO_LINE = 'var(--subtle)'
const fmtPoints = (value: number) =>
  `${value >= 0 ? '+' : '−'}${(Math.abs(value) * 100).toFixed(1)}%p`

/**
 * Score format of the picked taskset: % and %p for pass rates, the benchmark's unit otherwise.
 * History draws one taskset, so there is only one kind.
 */
function scoreFormatOf(scoring: ScoreConfig | undefined) {
  if (!scoring || isAccuracy(scoring))
    return {
      value: pct,
      delta: fmtPoints,
      spread: (value: number) => `${(value * 100).toFixed(1)}%p`,
      tick: (value: number) => `${Math.round(value * 100)}%`,
      floor: 0,
      ceil: 1,
      pad: 0.08,
    }
  return {
    value: (value: number) => formatScore(scoring, value),
    delta: (value: number) => formatScoreDelta(scoring, value),
    spread: (value: number) => formatScoreSpread(scoring, value),
    tick: (value: number) =>
      scoring.unit === 'pt'
        ? String(Math.round(value * 100))
        : scoring.unit === 'x'
          ? `${value.toFixed(1)}×`
          : value.toFixed(1),
    floor: scoring.reward_min,
    ceil: scoring.reward_max ?? Infinity,
    pad: scoring.unit === 'x' ? 0.2 : 0.08,
  }
}
const msOf = (run: RunSummary) => asUtcDate(startOf(run)).getTime()

type Repeat = { run: RunSummary; rep: number; score: number; at: number }
type Group = {
  key: string
  label: string
  sha: string | null
  repeats: Repeat[]
  first: number
  last: number
}
type Cell = { mean: number; n: number; sd: number; at: number; cost: number }
type Mark = {
  x: number
  y: number
  model: string
  title: string
  rows: [string, string][]
  href: string | null
  mean: number
  sd: number
  n: number
}
type Axis = 'commit' | 'date'
type View = 'runs' | 'avg'

function cellOf(group: Group, model: string): Cell | null {
  const repeats = group.repeats.filter((r) => r.run.model === model)
  if (repeats.length === 0) return null
  const scores = repeats.map((r) => r.score)
  return {
    mean: mean(scores),
    n: repeats.length,
    sd: sd(scores),
    at: mean(repeats.map((r) => r.at)),
    cost: mean(repeats.map((r) => r.run.cost_usd)),
  }
}

function MarkTip({ mark }: { mark: Mark }) {
  const { t } = useTranslation()
  return (
    <div className="grid w-max max-w-[260px] min-w-[176px]">
      <p className="mb-1 flex items-center gap-1.5 font-semibold">
        <i
          className="inline-block size-2 rounded-full"
          style={{ background: mark.model }}
          aria-hidden="true"
        />
        {mark.title}
      </p>
      {mark.rows.map(([label, value]) => (
        <p key={label} className="flex justify-between gap-3">
          <span>{label}</span>
          <span className="font-mono">{value}</span>
        </p>
      ))}
      {mark.href && <p className="mt-1">{t('experiments.historyTab.markOpens')}</p>}
    </div>
  )
}

const CHART_H = 260
const FALLBACK_W = 900

function HistoryChart({
  groups,
  colors,
  drawn,
  view,
  axis,
}: {
  groups: Group[]
  colors: Map<string, string>
  /** Models drawn as lines. */
  drawn: string[]
  view: View
  axis: Axis
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)

  // Match the viewBox width to the real width; scaling
  // a fixed width would enlarge text and dots too.
  useEffect(() => {
    const element = box.current
    if (!element) return
    const observer = new ResizeObserver(() => setWidth(element.getBoundingClientRect().width))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  const W = width || FALLBACK_W
  const all = groups.flatMap((g) => g.repeats)
  const t0 = Math.min(...all.map((r) => r.at))
  const t1 = Math.max(...all.map((r) => r.at))
  const dateShare = (at: number) => (t1 > t0 ? (at - t0) / (t1 - t0) : 0.5)
  const commitShare = (gi: number) => (groups.length > 1 ? gi / (groups.length - 1) : 0.5)

  const longest = Math.max(0, ...drawn.map((m) => modelShortOf(m).length))
  const L = 46
  // End labels carry a change (+20.0%p, about 8 characters)
  // under the model name, so keep at least that much room.
  const R = 18 + Math.max(longest * 6.8, 8 * 6.3)
  const T = 22
  const B = axis === 'commit' ? 44 : 30
  // Fit the y range to the values; a fixed 0–100% flattens differences between commits.
  const format = scoreFormatOf(all[0]?.run.scoring)
  const scores = all.map((r) => r.score)
  const lo = Math.max(format.floor, Math.floor((Math.min(...scores) - format.pad) * 10) / 10)
  const hi = Math.min(format.ceil, Math.ceil((Math.max(...scores) + format.pad) * 10) / 10)
  const stepY = hi - lo > 2 ? 0.5 : hi - lo > 0.5 ? 0.2 : 0.1
  const yTicks: number[] = []
  for (let v = lo; v <= hi + 1e-9; v += stepY) yTicks.push(+v.toFixed(2))
  const px = (u: number) => L + u * (W - L - R)
  const py = (v: number) => T + (1 - (v - lo) / Math.max(1e-9, hi - lo)) * (CHART_H - T - B)

  const lines = drawn.map((model) => {
    const points = groups.flatMap((group, gi) => {
      const cell = cellOf(group, model)
      if (!cell) return []
      return [
        {
          x: px(axis === 'commit' ? commitShare(gi) : dateShare(cell.at)),
          y: py(cell.mean),
          group,
          cell,
        },
      ]
    })
    return { model, points }
  })

  const marks: Mark[] =
    view === 'runs'
      ? groups.flatMap((group, gi) =>
          group.repeats.map((r) => {
            const jitter = axis === 'commit' && group.repeats.length > 1 ? ((r.rep % 5) - 2) * 5 : 0
            return {
              x: px(axis === 'commit' ? commitShare(gi) : dateShare(r.at)) + jitter,
              y: py(r.score),
              model: r.run.model,
              title: `${versionOf(r.run)} · ${modelShortOf(r.run.model)} #${r.rep}`,
              rows: [
                [
                  'Score',
                  isAccuracy(r.run.scoring)
                    ? `${pct(r.score)} (${scorePointsTextOf(r.run)}/${taskTotalOf(r.run)})`
                    : format.value(r.score),
                ],
                ['Cost', costOf(r.run.cost_usd)],
                ['Duration', durationOf(r.run)],
                ['Started', startedOf(r.run)],
              ],
              href: pathOfRun(r.run),
              mean: r.score,
              sd: 0,
              n: 1,
            }
          }),
        )
      : lines.flatMap((line) =>
          line.points.map((p, i) => ({
            x: p.x,
            y: p.y,
            model: line.model,
            title: `${p.group.label} · ${modelShortOf(line.model)}`,
            rows: [
              ['Average', format.value(p.cell.mean)],
              ['Runs', String(p.cell.n)],
              ['Std dev', p.cell.n > 1 ? format.spread(p.cell.sd) : '—'],
              ['vs prev', i ? format.delta(p.cell.mean - line.points[i - 1].cell.mean) : '—'],
              ['Cost / run', costOf(p.cell.cost)],
            ] as [string, string][],
            href: null,
            mean: p.cell.mean,
            sd: p.cell.sd,
            n: p.cell.n,
          })),
        )

  const dateTicks = Math.min(6, Math.max(2, groups.length))
  const ticks =
    axis === 'commit'
      ? groups.map((group, gi) => ({
          x: px(commitShare(gi)),
          label: group.label,
          sub: stampOf(new Date(group.last).toISOString()).slice(0, 5),
        }))
      : Array.from({ length: dateTicks }, (_, i) => {
          const u = i / (dateTicks - 1)
          return {
            x: px(u),
            label: stampOf(new Date(t0 + u * (t1 - t0)).toISOString()).slice(0, 5),
            sub: '',
          }
        })

  return (
    <div ref={box}>
      <svg
        viewBox={`0 0 ${W} ${CHART_H}`}
        role="img"
        aria-label={t('experiments.historyTab.chartLabel')}
        className="block h-auto w-full font-mono text-[10.5px]"
      >
        {yTicks.map((v) => (
          <g key={v}>
            <line
              x1={L}
              x2={W - R}
              y1={py(v)}
              y2={py(v)}
              className="stroke-border"
              strokeWidth={Math.abs(v - lo) < 1e-9 ? 1.2 : 1}
              opacity={Math.abs(v - lo) < 1e-9 ? 1 : 0.7}
            />
            <text x={L - 8} y={py(v) + 3.5} textAnchor="end" className="fill-subtle">
              {format.tick(v)}
            </text>
          </g>
        ))}
        {ticks.map((t, i) => (
          <g key={i}>
            <line x1={t.x} x2={t.x} y1={py(lo)} y2={py(lo) + 4} className="stroke-input" />
            <text
              x={t.x}
              y={CHART_H - B + 16}
              textAnchor="middle"
              className="fill-muted-foreground"
              fontWeight={600}
            >
              {t.label}
            </text>
            {t.sub && (
              <text x={t.x} y={CHART_H - B + 29} textAnchor="middle" className="fill-subtle">
                {t.sub}
              </text>
            )}
          </g>
        ))}
        {drawn.length === 1 &&
          lines.map(
            (line) =>
              line.points.length > 1 && (
                <path
                  key={line.model}
                  d={`M${line.points[0].x} ${py(lo)} ${line.points.map((p) => `L${p.x} ${p.y}`).join(' ')} L${line.points[line.points.length - 1].x} ${py(lo)} Z`}
                  fill={colors.get(line.model)}
                  opacity={0.07}
                />
              ),
          )}
        {lines.map(
          (line) =>
            line.points.length > 1 && (
              <polyline
                key={line.model}
                points={line.points.map((p) => `${p.x},${p.y}`).join(' ')}
                fill="none"
                stroke={colors.get(line.model)}
                strokeWidth={2}
                strokeLinecap="round"
                strokeLinejoin="round"
                opacity={view === 'runs' ? 0.35 : 1}
              />
            ),
        )}
        {view === 'avg' &&
          marks.map(
            (k, i) =>
              k.n > 1 && (
                <line
                  key={i}
                  x1={k.x}
                  x2={k.x}
                  y1={py(Math.min(hi, k.mean + k.sd))}
                  y2={py(Math.max(lo, k.mean - k.sd))}
                  stroke={colors.get(k.model)}
                  strokeWidth={1.5}
                  opacity={0.45}
                />
              ),
          )}
        {lines.map((line) => {
          if (line.points.length === 0) return null
          const end = line.points[line.points.length - 1]
          const prev = line.points[line.points.length - 2]
          const delta = prev ? end.cell.mean - prev.cell.mean : null
          // On a date axis the last repeat's dots sit right
          // of the mean dot, so the label goes right of them.
          const labelX =
            Math.max(end.x, ...marks.filter((k) => k.model === line.model).map((k) => k.x)) + 10
          return (
            <g key={line.model}>
              <text
                x={labelX}
                y={end.y + 4}
                fill={colors.get(line.model)}
                className="font-sans"
                fontSize={11}
                fontWeight={600}
              >
                {modelShortOf(line.model)}
              </text>
              {delta !== null && (
                <text
                  x={labelX}
                  y={end.y + 17}
                  className={delta >= 0 ? 'fill-good' : 'fill-crit'}
                  fontSize={10.5}
                >
                  {format.delta(delta)}
                </text>
              )}
            </g>
          )
        })}
        {marks.map((k, i) => {
          const c = colors.get(k.model) ?? NO_LINE
          const open = k.href ? () => navigate(k.href as string) : undefined
          return (
            <Tooltip key={i} label={<MarkTip mark={{ ...k, model: c }} />} className="max-w-none">
              <g
                tabIndex={0}
                role={k.href ? 'link' : 'img'}
                aria-label={`${k.title} ${k.rows[0][1]}`}
                className="group cursor-pointer outline-none"
                onClick={open}
                onKeyDown={(event) => event.key === 'Enter' && open?.()}
              >
                <circle
                  cx={k.x}
                  cy={k.y}
                  r={view === 'runs' ? 3.5 : 5}
                  fill={c}
                  className="stroke-card group-hover:stroke-foreground group-focus-visible:stroke-foreground"
                  strokeWidth={1.5}
                  opacity={view === 'runs' ? 0.85 : 1}
                />
                <circle cx={k.x} cy={k.y} r={9} fill="transparent" />
              </g>
            </Tooltip>
          )
        })}
      </svg>
    </div>
  )
}

function Legend({ drawn, colors }: { drawn: string[]; colors: Map<string, string> }) {
  if (drawn.length < 2) return null
  return (
    <div className="mt-1 mb-1.5 flex flex-wrap gap-3 text-[11.5px] text-muted-foreground">
      {drawn.map((model) => (
        <span key={model} className="inline-flex items-center gap-1.5">
          <i
            className="inline-block size-[9px] rounded-full"
            style={{ background: colors.get(model) }}
            aria-hidden="true"
          />
          {modelShortOf(model)}
        </span>
      ))}
    </div>
  )
}

function Controls({ children, right }: { children: React.ReactNode; right?: React.ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {children}
      <span className="flex-1" />
      {right}
    </div>
  )
}

/**
 * The harness selection is only in each repeat's
 * detail, not the list, so it is read per expanded row.
 */
function HarnessCell({ run, agentSdk }: { run: RunSummary; agentSdk: boolean }) {
  const { data } = useRun(run.id, { poll: false })
  return (
    <TableCell className={META}>
      {agentSdk && data ? (data.harness_selection ? 'custom' : 'All on') : '–'}
    </TableCell>
  )
}

/** Repeat table of an expanded commit. */
function CommitRuns({ group, agent }: { group: Group; agent: Agent }) {
  const navigate = useNavigate()
  const { data: runtimes } = useRuntimes()
  const agentSdk = runtimeOf(runtimes, agent.runtime)?.takes_log_level ?? false
  return (
    <table className="w-full border-collapse text-[13px]">
      <TableHeader>
        <TableRow>
          <TableHead className="bg-transparent">Run</TableHead>
          <TableHead className="bg-transparent">Model</TableHead>
          <TableHead className="bg-transparent">Harness</TableHead>
          <TableHead numeric className="bg-transparent">
            Score
          </TableHead>
          <TableHead numeric className="bg-transparent">
            Cost
          </TableHead>
          <TableHead numeric className="bg-transparent">
            Duration
          </TableHead>
          <TableHead className="bg-transparent">Started</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {group.repeats.map((r) => (
          <TableRow
            key={r.run.id}
            tabIndex={0}
            className="cursor-pointer"
            onClick={() => navigate(pathOfRun(r.run))}
            onKeyDown={(event) => event.key === 'Enter' && navigate(pathOfRun(r.run))}
          >
            <TableCell>
              {variantLabelOf(r.run)} <span className={META}>#{r.rep}</span>
            </TableCell>
            <TableCell className={META}>{modelShortOf(r.run.model)}</TableCell>
            <HarnessCell run={r.run} agentSdk={agentSdk} />
            <TableCell numeric>
              {isAccuracy(r.run.scoring) ? (
                <>
                  {scorePointsTextOf(r.run)}/{taskTotalOf(r.run)}{' '}
                  <span className={SUB}>{pct(r.score)}</span>
                </>
              ) : (
                formatScore(r.run.scoring, r.score)
              )}
            </TableCell>
            <TableCell numeric>{costOf(r.run.cost_usd)}</TableCell>
            <TableCell numeric>{durationOf(r.run)}</TableCell>
            <TableCell className={META}>{startedOf(r.run)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </table>
  )
}

export function HistoryTab({ experiment }: { experiment: Experiment }) {
  const { t } = useTranslation()
  const [searchParams, setSearchParams] = useSearchParams()
  const active = useAgents(false, experiment.id)
  const archived = useAgents(true, experiment.id)
  const runsQuery = useRuns()
  const names = useTaskSetNames()

  const [taskset, setTaskset] = useState('')
  const [modelFilter, setModelFilter] = useState('')
  const [view, setView] = useState<View>('runs')
  const [axis, setAxis] = useState<Axis>('commit')
  const [open, setOpen] = useState<Set<string>>(new Set())

  const agents = useMemo(() => {
    const byId = new Map<string, Agent>()
    for (const agent of [...(active.data ?? []), ...(archived.data ?? [])])
      byId.set(agent.id, agent)
    return [...byId.values()]
  }, [active.data, archived.data])

  const asked = searchParams.get('agent')
  const agent =
    agents.find((a) => a.id === asked) ?? agents.find((a) => a.repo !== '') ?? agents[0] ?? null
  const commits = useAgentCommits(experiment.id, agent?.repo ? agent.id : '')

  const experimentRuns = useMemo(
    () => benchmarkRunsOf(runsQuery.data ?? [], experiment.id),
    [runsQuery.data, experiment.id],
  )
  const variants = useMemo(() => variantsOf(experimentRuns), [experimentRuns])
  const agentRuns = useMemo(
    () => experimentRuns.filter((run) => run.agent_id === agent?.id),
    [experimentRuns, agent?.id],
  )

  const tasksets = useMemo(() => {
    const counts = new Map<string, number>()
    for (const run of agentRuns)
      counts.set(tasksetKeyOf(run), (counts.get(tasksetKeyOf(run)) ?? 0) + 1)
    return tasksetsOf(agentRuns).map((key) => ({
      key,
      count: counts.get(key) ?? 0,
      label: tasksetLabelOf(
        agentRuns.find((run) => tasksetKeyOf(run) === key)!,
        names,
      ),
    }))
  }, [agentRuns, names])

  if (active.isPending || archived.isPending || runsQuery.isPending)
    return <Skeleton className="h-64" />

  const failure = active.error ?? archived.error ?? runsQuery.error
  if (failure) {
    return (
      <Empty>
        <EmptyTitle>{loadFailure(failure)}</EmptyTitle>
      </Empty>
    )
  }

  if (!agent) {
    return (
      <Empty>
        <EmptyTitle>{t('experiments.historyTab.noAgents')}</EmptyTitle>
      </Empty>
    )
  }

  const selectAgent = (id: string) => {
    setTaskset('')
    setModelFilter('')
    setOpen(new Set())
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.set('agent', id)
        return next
      },
      { replace: true },
    )
  }

  const tasksetKey = tasksets.some((t) => t.key === taskset) ? taskset : (tasksets[0]?.key ?? '')
  const tasksetRuns = agentRuns.filter((run) => tasksetKeyOf(run) === tasksetKey)
  const models = [...new Set(tasksetRuns.map((run) => run.model))].sort()
  const model = models.includes(modelFilter) ? modelFilter : ''

  const agentSelect = (
    <AttachedSelect
      label="Agent"
      id="history-agent"
      value={agent.id}
      onChange={selectAgent}
      options={agents.map((a) => ({
        value: a.id,
        label: a.repo ? a.name : t('experiments.historyTab.agentNoCommits', { name: a.name }),
      }))}
    />
  )
  const tasksetSelect = tasksets.length > 0 && (
    <AttachedSelect
      label="Taskset"
      id="history-taskset"
      value={tasksetKey}
      onChange={setTaskset}
      options={tasksets.map((t) => ({
        value: t.key,
        label: `${shortTasksetLabel(t.label)} (${t.count})`,
      }))}
    />
  )
  const modelSelect = models.length > 1 && (
    <AttachedSelect
      label="Model"
      id="history-model"
      value={model || ALL}
      onChange={(value) => setModelFilter(value === ALL ? '' : value)}
      options={[
        { value: ALL, label: `All models (${models.length})` },
        ...models.map((m) => ({ value: m, label: modelShortOf(m) })),
      ]}
    />
  )
  const switches = (
    <>
      <Segmented aria-label="View" value={view} onValueChange={(v) => setView(v as View)}>
        <SegmentedItem value="runs">Runs</SegmentedItem>
        <SegmentedItem value="avg">Commit avg</SegmentedItem>
      </Segmented>
      <Segmented aria-label="Axis" value={axis} onValueChange={(v) => setAxis(v as Axis)}>
        <SegmentedItem value="commit">Commit order</SegmentedItem>
        <SegmentedItem value="date">Date</SegmentedItem>
      </Segmented>
    </>
  )
  const controls = (
    <Controls right={switches}>
      {agentSelect}
      {tasksetSelect}
      {agent.repo && modelSelect}
    </Controls>
  )

  if (!agent.repo) {
    return (
      <>
        {controls}
        <Empty>
          <EmptyTitle>{t('experiments.historyTab.noCommitsTitle')}</EmptyTitle>
          <EmptyDescription>{t('experiments.historyTab.noCommitsDescription')}</EmptyDescription>
        </Empty>
      </>
    )
  }

  // Plottable repeats: finished with at least one scored
  // problem; drawing none as 0 would look like nothing solved.
  const variantOf = new Map<RunSummary, Variant>()
  for (const variant of variants) for (const run of variant.repeats) variantOf.set(run, variant)
  const plotted: Repeat[] = tasksetRuns
    .filter((run) => (!model || run.model === model) && run.status === 'completed' && run.done > 0)
    .map((run) => ({
      run,
      rep: repeatNumberOf(variantOf.get(run)!, run),
      score: scoreRatioOf(run),
      at: msOf(run),
    }))

  if (plotted.length === 0) {
    return (
      <>
        {controls}
        <Empty>
          <EmptyTitle>{t('experiments.historyTab.noRunsTitle')}</EmptyTitle>
          <EmptyDescription>{t('experiments.historyTab.noRunsDescription')}</EmptyDescription>
        </Empty>
      </>
    )
  }

  // Commit groups ordered by first run time, not by GitHub commit date.
  const messages = new Map((commits.data ?? []).map((c) => [c.sha, c.message]))
  const byVersion = new Map<string, Repeat[]>()
  for (const repeat of plotted) {
    const key = repeat.run.agent_git_sha ?? repeat.run.agent_ref ?? ''
    byVersion.set(key, [...(byVersion.get(key) ?? []), repeat])
  }
  const groups: Group[] = [...byVersion].map(([key, repeats]) => ({
    key,
    label: versionOf(repeats[0].run),
    sha: repeats[0].run.agent_git_sha,
    repeats: repeats.slice().sort((a, b) => b.at - a.at),
    first: Math.min(...repeats.map((r) => r.at)),
    last: Math.max(...repeats.map((r) => r.at)),
  }))
  groups.sort((a, b) => a.first - b.first)
  // Only one taskset is drawn, so there is one score kind.
  const scoring = groups[0]?.repeats[0]?.run.scoring
  const scoreFormat = scoreFormatOf(scoring)

  const activeModels = [...new Set(plotted.map((r) => r.run.model))].sort()
  const drawn = activeModels.slice(0, COLORS)
  const colors = colorsOf(models, drawn)
  const tasksetLabel = tasksets.find((t) => t.key === tasksetKey)?.label ?? ''
  const toggle = (key: string) =>
    setOpen((prev) => {
      const next = new Set(prev)
      if (!next.delete(key)) next.add(key)
      return next
    })

  return (
    <>
      {controls}
      <div className="overflow-hidden rounded-lg border bg-card">
        <div className="flex flex-wrap items-baseline justify-between gap-2 border-b px-4 py-2.5">
          <h2 className="text-[15px] font-semibold">
            <ScoreHead
              scoring={scoring}
              method={groups[0]?.repeats[0]?.run.scoring_method}
              title="Score"
            />
            <span className="ml-1 text-xs font-normal text-muted-foreground">
              {view === 'runs'
                ? t('experiments.historyTab.pointsByRepeat')
                : t('experiments.historyTab.pointsByModel')}
              {drawn.length < activeModels.length &&
                ` ${t('experiments.historyTab.undrawnModels', { count: activeModels.length - drawn.length })}`}
            </span>
          </h2>
          <span className={`${SUB} min-w-0 truncate`} title={`${agent.name} · ${tasksetLabel}`}>
            {agent.name} · {tasksetLabel}
          </span>
        </div>
        <div className="px-4 pt-2 pb-4">
          <Legend drawn={drawn} colors={colors} />
          <HistoryChart groups={groups} colors={colors} drawn={drawn} view={view} axis={axis} />
          <p className={`${SUB} mt-1.5`}>
            {t('experiments.historyTab.chartNote')}{' '}
            {view === 'runs' && t('experiments.historyTab.clickToOpen')}
          </p>
        </div>
      </div>

      <h2 className="mt-5 mb-2 text-[15px] font-semibold">
        Commits
        <span className="ml-1 text-xs font-normal text-muted-foreground">
          {t('experiments.historyTab.commitCount', { count: groups.length })}
        </span>
      </h2>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Commit</TableHead>
            <TableHead>Last run</TableHead>
            <TableHead numeric>Runs</TableHead>
            {activeModels.map((m) => (
              <TableHead key={m} numeric>
                {colors.has(m) && (
                  <span
                    className="mr-1.5 inline-block size-2 rounded-full align-[-1px]"
                    style={{ background: colors.get(m) }}
                    aria-hidden="true"
                  />
                )}
                {modelShortOf(m)}
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {groups
            .slice()
            .sort((a, b) => b.last - a.last)
            .map((group) => {
              const expanded = open.has(group.key)
              const last = group.repeats[0]
              const message = group.sha ? messages.get(group.sha) : undefined
              return (
                <Fragment key={group.key}>
                  <TableRow className="cursor-pointer" onClick={() => toggle(group.key)}>
                    <TableCell>
                      <span className="inline-flex items-center gap-1.5">
                        <Button
                          variant="ghost"
                          size="icon-xs"
                          aria-label={
                            expanded
                              ? t('experiments.historyTab.collapse')
                              : t('experiments.historyTab.expand')
                          }
                          aria-expanded={expanded}
                        >
                          {expanded ? <ChevronDownIcon /> : <ChevronRightIcon />}
                        </Button>
                        {group.sha ? (
                          <TextLink
                            href={`https://github.com/${agent.repo}/commit/${group.sha}`}
                            target="_blank"
                            rel="noreferrer"
                            className="font-mono"
                            onClick={(event) => event.stopPropagation()}
                          >
                            {group.label}
                          </TextLink>
                        ) : (
                          <span className="font-mono">{group.label}</span>
                        )}
                        {message && <span className={SUB}>{message}</span>}
                      </span>
                    </TableCell>
                    <TableCell>
                      {variantLabelOf(last.run)} <span className={META}>#{last.rep}</span>
                      <span className={`${SUB} block`}>
                        <time>{startedOf(last.run)}</time>
                        {group.repeats.length > 1 && ` · +${group.repeats.length - 1} more`}
                      </span>
                    </TableCell>
                    <TableCell numeric>{group.repeats.length}</TableCell>
                    {activeModels.map((m) => {
                      const cell = cellOf(group, m)
                      return (
                        <TableCell key={m} numeric>
                          {cell ? (
                            <>
                              {scoreFormat.value(cell.mean)}
                              {cell.n > 1 && (
                                <span className={SUB}>
                                  {' '}
                                  ±{' '}
                                  {!scoring || isAccuracy(scoring)
                                    ? (cell.sd * 100).toFixed(1)
                                    : scoreFormat.spread(cell.sd)}{' '}
                                  · {cell.n}
                                </span>
                              )}
                            </>
                          ) : (
                            <span className={SUB}>–</span>
                          )}
                        </TableCell>
                      )
                    })}
                  </TableRow>
                  {expanded && (
                    <TableRow className="bg-secondary/40 hover:bg-secondary/40">
                      <TableCell
                        colSpan={3 + activeModels.length}
                        className="h-auto pt-1 pr-3 pb-2.5 pl-9"
                      >
                        <CommitRuns group={group} agent={agent} />
                      </TableCell>
                    </TableRow>
                  )}
                </Fragment>
              )
            })}
        </TableBody>
      </Table>
      <p className={`${SUB} mt-2`}>{t('experiments.historyTab.modelColumnsNote')}</p>
    </>
  )
}
