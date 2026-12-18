import type { SpanNode } from '@/api/queries/runs'
import { hitRate, percent } from '@/routes/runs/format'
import { seconds, type TraceModel } from '@/routes/trace/format'

/**
 * Time and tokens of one turn, shared by the Trace of
 * problems, Workflows runs and Agents conversations.
 */
export type TurnMetrics = {
  turn: SpanNode
  /** llm and tool spans under the turn, in start order */
  calls: SpanNode[]
  llmCount: number
  toolCount: number
  /**
   * Subagent turns hanging under it; the server attaches
   * them as turns under the tool that called the subagent
   */
  subagentCount: number
  duration: number
  /** Union of llm intervals; overlapping calls count once */
  model: number
  /** tool intervals not overlapping llm; model, tool and other add up to duration */
  tool: number
  /** Turn time minus the union of llm and tool intervals */
  other: number
  /** Share of model time taken by failed calls */
  failed: number
  input: number
  cached: number
  output: number
  /** Sum over calls carrying a cost, or null when none do; the turn's own usage when it has one */
  cost: number | null
  /** Whether an llm call lacks a cost record; with turn usage, whether that cost is missing */
  costMissing: boolean
}

type Interval = [number, number]

/** Length of the union of intervals, without counting overlaps twice. */
export function unionLength(intervals: Interval[]) {
  const sorted = intervals.filter(([a, b]) => b > a).sort((x, y) => x[0] - y[0])
  let total = 0
  let edge = -Infinity
  for (const [start, end] of sorted) {
    const from = Math.max(start, edge)
    if (end > from) total += end - from
    edge = Math.max(edge, end)
  }
  return total
}

/** Collect llm and tool spans under the turn, including calls made through steps and subagents. */
export function callsOf(model: TraceModel, turn: SpanNode) {
  const found: SpanNode[] = []
  const walk = (id: string) => {
    for (const child of model.children.get(id) ?? []) {
      if (child.kind === 'llm' || child.kind === 'tool') found.push(child)
      walk(child.span_id)
    }
  }
  walk(turn.span_id)
  return found.sort((a, b) => a.start - b.start)
}

/** Number of non-root turns under the span; each subagent is one turn. */
function nestedTurns(model: TraceModel, span: SpanNode): number {
  let count = 0
  for (const child of model.children.get(span.span_id) ?? [])
    count += (child.kind === 'turn' ? 1 : 0) + nestedTurns(model, child)
  return count
}

/**
 * Calls not finished yet; finished spans can also have a null
 * ok, so like `TraceTree` only spans without a duration count.
 */
export function isRunning(node: SpanNode, live: boolean) {
  return live && node.ok === null && node.end === node.start
}

export function turnMetrics(model: TraceModel, turn: SpanNode): TurnMetrics {
  const calls = callsOf(model, turn)
  const clip = (node: SpanNode): Interval => [
    Math.max(node.start, turn.start),
    Math.min(node.end, turn.end),
  ]
  const llms = calls.filter((node) => node.kind === 'llm')
  const duration = Math.max(0, turn.end - turn.start)
  const modelTime = unionLength(llms.map(clip))
  const busy = unionLength(calls.map(clip))
  const failedRaw = unionLength(llms.filter((node) => node.ok === false).map(clip))
  const sum = (pick: (node: SpanNode) => number | null | undefined) =>
    llms.reduce((carry, node) => carry + (pick(node) ?? 0), 0)
  const priced = llms.filter((node) => node.usage?.cost_usd != null)
  // Workflows and Agents spans put stage metrics on the turn and clear llm usage below it
  // (server `workflow_spans`), so the turn's values are its total.
  const own = turn.usage
  const usage = own
    ? {
        input: own.input_tokens ?? 0,
        cached: own.cached_tokens ?? 0,
        output: own.output_tokens ?? 0,
        cost: own.cost_usd,
        costMissing: own.cost_usd === null,
      }
    : {
        input: sum((node) => node.usage?.input_tokens),
        cached: sum((node) => node.usage?.cached_tokens),
        output: sum((node) => node.usage?.output_tokens),
        cost: priced.length ? sum((node) => node.usage?.cost_usd) : null,
        costMissing: priced.length < llms.length,
      }
  return {
    turn,
    calls,
    llmCount: llms.length,
    toolCount: calls.length - llms.length,
    subagentCount: nestedTurns(model, turn),
    duration,
    model: modelTime,
    tool: busy - modelTime,
    other: Math.max(0, duration - busy),
    failed: Math.min(failedRaw, modelTime),
    ...usage,
  }
}

/** Metrics per turn of the trace, counting root turns only. */
export function turnRows(model: TraceModel) {
  return model.roots.filter((node) => node.kind === 'turn').map((turn) => turnMetrics(model, turn))
}

/** Row unit of the Metrics table: step when the turn has steps, otherwise turn. */
export type MetricUnit = 'step' | 'turn'

/**
 * Rows of the Metrics table: one per step, and one per turn for turns without steps.
 * `turns` are the turn values the Total row sums, so time and calls outside steps are not lost.
 */
export function metricRows(model: TraceModel): {
  unit: MetricUnit
  rows: TurnMetrics[]
  turns: TurnMetrics[]
} {
  const turns = model.roots.filter((node) => node.kind === 'turn')
  const stepsOf = (turn: SpanNode) =>
    (model.children.get(turn.span_id) ?? []).filter((node) => node.kind === 'step')
  const totals = turns.map((turn) => turnMetrics(model, turn))
  if (!turns.some((turn) => stepsOf(turn).length > 0))
    return { unit: 'turn', rows: totals, turns: totals }
  const rows = turns.flatMap((turn, index) => {
    const steps = stepsOf(turn)
    return steps.length ? steps.map((step) => turnMetrics(model, step)) : [totals[index]]
  })
  return { unit: 'step', rows, turns: totals }
}

/** Sum over several turns, also counting turns without a cost record. */
export function turnTotals(rows: TurnMetrics[]) {
  return {
    duration: rows.reduce((carry, row) => carry + row.duration, 0),
    model: rows.reduce((carry, row) => carry + row.model, 0),
    input: rows.reduce((carry, row) => carry + row.input, 0),
    cached: rows.reduce((carry, row) => carry + row.cached, 0),
    output: rows.reduce((carry, row) => carry + row.output, 0),
    cost: rows.some((row) => row.cost !== null)
      ? rows.reduce((carry, row) => carry + (row.cost ?? 0), 0)
      : null,
    costMissing: rows.filter((row) => row.costMissing).length,
  }
}

/**
 * Turn cost format, with the same digits in the problem
 * Trace table and the Agents conversation summary.
 */
export const turnCost = (value: number | null) => (value === null ? '—' : `$${value.toFixed(3)}`)

/**
 * Turn row summary of an Agents conversation; the duration column shows the time.
 * The cost part keeps its `$` even without a cost, so it is clear which value is empty.
 */
export function turnSummary(row: TurnMetrics) {
  return `model ${seconds(row.model)} · cache ${percent(hitRate(row.cached, row.input))} · ${row.cost === null ? '$—' : turnCost(row.cost)}`
}

/** Segments of one model call; only calls matched with a serving record are split. */
export type CallPart = 'queue' | 'prefill' | 'decode' | 'rest' | 'model'

/**
 * Split calls with serving values into queue, prefill, decode, and the remaining call time.
 * Calls without serving values are not split.
 */
export function callParts(node: SpanNode): Partial<Record<CallPart, number>> {
  const duration = Math.max(0, node.end - node.start)
  const serving = node.serving
  if (!serving || serving.total === null) return { model: duration }
  const parts: Partial<Record<CallPart, number>> = {}
  if (serving.queued) parts.queue = serving.queued
  if (serving.prefill) parts.prefill = serving.prefill
  if (serving.decode) parts.decode = serving.decode
  const rest = Math.max(0, duration - serving.total)
  if (rest > 0) parts.rest = rest
  return Object.keys(parts).length ? parts : { model: duration }
}

/**
 * Bar segments: model call stages plus tool, Other,
 * the failed share and the running mark of call rows
 */
export type BarPart = CallPart | 'tool' | 'other' | 'failed' | 'running'

/**
 * Bar shares stacking turn time as model calls, tool and
 * Other; the failed share of model time is colored apart.
 */
export function turnParts(row: TurnMetrics): Partial<Record<BarPart, number>> {
  const parts: Partial<Record<BarPart, number>> = {}
  const settled = row.model - row.failed
  if (settled > 0) parts.model = settled
  if (row.failed > 0) parts.failed = row.failed
  if (row.tool > 0) parts.tool = row.tool
  if (row.other > 0) parts.other = row.other
  return parts
}

export type TurnSortKey = 'turn' | 'duration' | 'model' | 'input' | 'cache' | 'output' | 'cost'
export type TurnSort = { key: TurnSortKey; dir: 1 | -1 }
export type TurnRow = TurnMetrics & { index: number }

const SORT_VALUE: Record<TurnSortKey, (row: TurnRow) => number> = {
  turn: (row) => row.index,
  duration: (row) => row.duration,
  model: (row) => row.model,
  input: (row) => row.input,
  cache: (row) => hitRate(row.cached, row.input) ?? -1,
  output: (row) => row.output,
  cost: (row) => row.cost ?? -1,
}

/** Turn rows in table order; ↑↓ move in this order too. */
export function sortTurns(rows: TurnMetrics[], sort: TurnSort): TurnRow[] {
  const value = SORT_VALUE[sort.key]
  return rows
    .map((row, index) => ({ ...row, index }))
    .sort((a, b) => (value(a) - value(b)) * sort.dir)
}

/**
 * Clicking the same column flips direction; a new column
 * opens ascending for Turn, largest first for the rest.
 */
export function nextTurnSort(now: TurnSort, key: TurnSortKey): TurnSort {
  if (now.key === key) return { key, dir: now.dir === 1 ? -1 : 1 }
  return { key, dir: key === 'turn' ? 1 : -1 }
}
