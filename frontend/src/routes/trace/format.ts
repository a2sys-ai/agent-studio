/**
 * Calculations and formatting for the trace screens, as pure functions without queries or DOM,
 * so the hard parts (time axis and tree) stay testable apart from markup.
 */

import type { ProblemResult, ScoreConfig, SpanNode } from '@/api/queries/runs'
import type { TagColor } from '@/components/ui/tag'
import i18n from '@/i18n'
import { gradedOf, GRADED_PILL_TONES } from '@/routes/runs/format'
import { modelBar } from '@/routes/runs/modelUsage'

/** Chunks over 1,200 characters fold, with their size in the summary. */
export const FOLD_AT = 1200

/**
 * Minimum bar width (% of the total), since very short spans are zero wide on a linear scale.
 * The legend quotes this value, so the two never disagree.
 */
export const MIN_BAR_PERCENT = 0.6

/** Above this many spans, open collapsed; expanding 154 spans makes a 3,400px list. */
export const COLLAPSE_OVER = 40

/**
 * Values range from 0.038s to 1,412s, so the unit
 * changes; one format would not read well at both ends.
 */
export function seconds(value: number) {
  if (value < 1) return `${Math.round(value * 1000)}ms`
  if (value < 60) return `${value.toFixed(2)}s`
  return `${Math.floor(value / 60)}m ${String(Math.round(value % 60)).padStart(2, '0')}s`
}

/** Axis label, shorter than `seconds` so eight ticks fit on one line. */
export function tickLabel(value: number) {
  if (value === 0) return '0'
  if (value < 1) return `${Math.round(value * 1000)}ms`
  if (value < 60) return `${Math.round(value * 10) / 10}s`
  const minutes = Math.floor(value / 60)
  const rest = Math.round(value % 60)
  return rest ? `${minutes}m${rest}s` : `${minutes}m`
}

/** Token count; null means the provider did not report it, kept apart from 0. */
export function tokens(value: number | null) {
  return value === null ? '—' : value.toLocaleString('en-US')
}

/** A single call costs amounts like $0.000861, so six decimals are shown. */
export function usd(value: number | null) {
  return value === null ? '—' : `$${value.toFixed(6)}`
}

/** Only human-friendly intervals; ticks like 3.4s get in the way of reading the axis. */
const STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600]

/**
 * Width of one axis label character (px), generous for the 10px font of the TraceTree axis header.
 */
const TICK_CHAR_PX = 7

/**
 * Time axis tick positions (seconds), with the count derived from width;
 * a fixed table would overlap labels when the handle narrows the index.
 */
export function axisMarks(total: number, width: number): number[] {
  if (!(total > 0)) return []
  const room = Math.max(2, Math.floor(width / 58))
  const step = STEPS.find((candidate) => total / candidate <= room) ?? total / room

  const marks: number[] = []
  for (let at = 0; at <= total + 1e-9; at += step) marks.push(at)
  // The total label aligns right and the previous one centers; when they would overlap,
  // the previous tick becomes the total.
  const last = marks[marks.length - 1]
  const lastWidth = tickLabel(last).length * TICK_CHAR_PX
  const need = (last === 0 ? lastWidth : lastWidth / 2) + tickLabel(total).length * TICK_CHAR_PX + 4
  if (((total - last) / total) * width >= need) marks.push(total)
  else marks[marks.length - 1] = total
  return marks
}

export type TraceModel = {
  byId: Map<string, SpanNode>
  /** Parent `span_id` → children; sibling order is set by `by` in `traceModel` */
  children: Map<string, SpanNode[]>
  /** Each prompt creates a parentless `turn`, so there are several roots */
  roots: SpanNode[]
  /**
   * Tools called again with the same arguments; computed
   * over the whole trace since one span cannot tell
   */
  repeated: ReadonlySet<string>
  /** Per `llm` call, how many leading messages match the previous call; the body folds that many */
  carried: Map<string, number>
  /** Previous `llm` call compared for `carried`; the first call has none and is absent */
  carriedFrom: Map<string, string>
  /**
   * Tool call pairs: the llm that requested and the tool that ran, keyed by `callKey`.
   * Computed over the whole trace since one span cannot tell its pair
   */
  calls: Map<string, CallPair>
  /** Time axis origin (epoch seconds) and total length (seconds) */
  start: number
  total: number
  /** Full view order: children after their parent, as in the tree */
  ordered: SpanNode[]
  /**
   * Serving models recorded by `llm` spans, in name order.
   * With two or more, the minimap and tree split llm by model
   */
  served: string[]
}

/**
 * Derive everything the screen reads from the flat node array.
 * `by` orders siblings only; use `'end'` while running, since spans are recorded when calls end.
 */
export function traceModel(nodes: SpanNode[], by: 'start' | 'end' = 'start'): TraceModel {
  const byStart = [...nodes].sort((a, b) => a.start - b.start)
  const byId = new Map(byStart.map((node) => [node.span_id, node]))
  const shown = by === 'start' ? byStart : [...nodes].sort((a, b) => a.end - b.end)

  const children = new Map<string, SpanNode[]>()
  const roots: SpanNode[] = []
  for (const node of shown) {
    const parentId = node.parent_span_id
    // A parent missing from the list makes the span a root; hanging it would hide the whole branch.
    if (parentId === null || !byId.has(parentId)) {
      roots.push(node)
      continue
    }
    const siblings = children.get(parentId)
    if (siblings) siblings.push(node)
    else children.set(parentId, [node])
  }

  const { carried, carriedFrom } = carriedOf(byStart)
  return {
    byId,
    children,
    roots,
    repeated: repeatedOf(byStart),
    carried,
    carriedFrom,
    calls: callsOf(byStart, byId),
    start: byStart.length ? byStart[0].start : 0,
    total: byStart.length ? Math.max(...byStart.map((node) => node.end)) - byStart[0].start : 0,
    ordered: ordered(roots, children),
    served: servedOf(byStart),
  }
}

function servedOf(nodes: SpanNode[]) {
  const names = new Set<string>()
  for (const node of nodes)
    if (node.kind === 'llm' && node.served_model) names.add(node.served_model)
  return [...names].sort()
}

/** Whether the trace has two or more serving models; with one, the screen stays as before. */
export function isMultiModelTrace(model: TraceModel) {
  return model.served.length >= 2
}

/**
 * Bar color of a span: the model color for `llm` in multi-model traces (`modelBar`),
 * the kind color otherwise.
 */
export function spanBarClass(model: TraceModel, node: SpanNode) {
  if (node.kind === 'llm' && isMultiModelTrace(model)) {
    return modelBar(model.served, node.served_model ?? null)
  }
  return barClass(node.kind)
}

/**
 * `llm` spans of that serving model, the `tool` spans that ran their calls, and ancestors.
 * Tools also match by `step`, since terminus-2 llm spans carry no call ids.
 */
export function modelAncestry(model: TraceModel, served: string): Set<string> {
  const llms = [...model.byId.values()].filter(
    (node) => node.kind === 'llm' && node.served_model === served,
  )
  const steps = new Set(llms.flatMap((node) => (node.step ? [stepKey(node.step)] : [])))
  const picked = [
    ...llms,
    ...[...model.byId.values()].filter(
      (node) => node.kind === 'tool' && node.step && steps.has(stepKey(node.step)),
    ),
  ]
  for (const pair of model.calls.values()) {
    if (pair.llm?.served_model === served && pair.tool) picked.push(pair.tool)
  }
  const keep = new Set<string>()
  for (const node of picked) {
    let current: SpanNode | undefined = node
    while (current && !keep.has(current.span_id)) {
      keep.add(current.span_id)
      current = current.parent_span_id ? model.byId.get(current.parent_span_id) : undefined
    }
  }
  return keep
}

function stepKey(step: NonNullable<SpanNode['step']>) {
  return `${step.part}:${step.step_id}`
}

/**
 * Spans that called the same tool again with the same
 * arguments; a looping model lights these up in a row.
 */
function repeatedOf(nodes: SpanNode[]) {
  const repeated = new Set<string>()
  const seen = new Set<string>()
  for (const node of nodes) {
    if (!isToolCall(node.kind)) continue
    const signature = `${node.name} ${JSON.stringify(node.input)}`
    if (seen.has(signature)) repeated.add(node.span_id)
    seen.add(signature)
  }
  return repeated
}

/**
 * Number of leading messages matching the previous call; each call resends the conversation so far.
 * Compared by content, not position, since turns fold tool calls and results into one final answer.
 */
function carriedOf(nodes: SpanNode[]) {
  const calls = nodes.filter((node) => node.kind === 'llm')
  const carried = new Map<string, number>()
  const carriedFrom = new Map<string, string>()
  // The branch a call belongs to. A step only wraps one call, so it is not a branch: when the
  // parent is a step, the step's parent (the turn) is the branch. Otherwise each step holds one
  // call, the same-branch rule never matches, and with a subagent in between a main call would be
  // compared with the subagent's call.
  const byId = new Map(nodes.map((node) => [node.span_id, node]))
  const branchOf = (call: SpanNode) => {
    const parent = byId.get(call.parent_span_id ?? '')
    return parent?.kind === 'step' ? parent.parent_span_id : call.parent_span_id
  }

  calls.forEach((call, index) => {
    // The previous call is the preceding one in the same branch, or for a branch's first call
    // the one right before it in time, so parallel branches and turns both work.
    const branch = branchOf(call)
    let previous: SpanNode | undefined
    for (let at = index - 1; at >= 0; at--) {
      if (branchOf(calls[at]) === branch) {
        previous = calls[at]
        break
      }
    }
    if (!previous && index > 0) previous = calls[index - 1]
    if (previous) carriedFrom.set(call.span_id, previous.span_id)

    const messages = messagesOf(call)
    const before = previous ? messagesOf(previous) : []
    let same = 0
    while (
      same < messages.length &&
      same < before.length &&
      JSON.stringify(messages[same]) === JSON.stringify(before[same])
    ) {
      same++
    }
    carried.set(call.span_id, same)
  })

  return { carried, carriedFrom }
}

/**
 * Overlay single-fetch values on a list node, since the list may cut long text and fields
 * like `error` and `usage`. Times and tree position keep the list values.
 */
export function withWhole(listed: SpanNode, whole: SpanNode): SpanNode {
  return {
    ...listed,
    input: whole.input,
    output: whole.output,
    input_chars: whole.input_chars,
    output_chars: whole.output_chars,
    input_truncated: whole.input_truncated,
    output_truncated: whole.output_truncated,
    error: whole.error,
    usage: whole.usage,
    tool_call_id: whole.tool_call_id,
    serving: whole.serving,
  }
}

/**
 * Whether a fork trial inherited this span from the
 * original run; it is not counted in this trace's totals.
 */
export function isInherited(node: SpanNode) {
  return Boolean(node.inherited_from)
}

/**
 * Whether the span counts in this trace's totals: inherited spans and the fork point
 * redisplayed from the fork's ATIF are not this trial's own records.
 */
export function isCounted(node: SpanNode) {
  return !node.inherited_from && !node.fork_point
}

/**
 * Move inherited spans on the time axis to right before the fork, since the original ran
 * hours or days earlier. Each inherited run shifts as a whole, keeping its internal gaps.
 */
export function placeInherited(nodes: SpanNode[]): SpanNode[] {
  const groups = new Map<string, SpanNode[]>()
  for (const node of nodes) {
    if (!node.inherited_from) continue
    const key = `${node.inherited_from.run_id}/${node.inherited_from.trial}`
    const group = groups.get(key)
    if (group) group.push(node)
    else groups.set(key, [node])
  }
  if (!groups.size) return nodes

  const own = nodes.filter((node) => !isInherited(node))
  const starts = (list: SpanNode[]) => Math.min(...list.map((node) => node.start))
  const shift = new Map<string, number>()
  // Stack from the latest run backwards; each run's order is its first start.
  const ordered = [...groups.values()].sort((a, b) => starts(b) - starts(a))
  let next = own.length ? starts(own) : Math.max(...ordered[0].map((node) => node.end))
  for (const group of ordered) {
    const delta = next - Math.max(...group.map((node) => node.end))
    for (const node of group) shift.set(node.span_id, delta)
    next = starts(group) + delta
  }
  return nodes.map((node) => {
    const delta = shift.get(node.span_id)
    return delta === undefined
      ? node
      : { ...node, start: node.start + delta, end: node.end + delta }
  })
}

/**
 * An `llm` input is a message array; anything else is treated as empty rather than forced into one.
 */
export function messagesOf(node: SpanNode): unknown[] {
  return Array.isArray(node.input) ? node.input : []
}

/**
 * `llm` input items and output share keys (only output lacks `tool_call_id`), so they
 * render as one card with `reasoning` and `content` apart from the JSON.
 */
export type Message = {
  role?: string
  content?: unknown
  reasoning?: string
  tool_calls?: ({ id?: string; function?: { name?: string; arguments?: string } } | null)[]
  tool_call_id?: string
}

/**
 * Read `llm` output as an assistant message, matching each producer's shape in one place.
 * null when the output is empty.
 */
export function replyMessageOf(node: SpanNode): Message | null {
  const output = node.output
  if (output === null || output === undefined || output === '') return null
  if (typeof output !== 'object' || Array.isArray(output)) {
    return { role: 'assistant', content: output }
  }
  if ('message' in output && !('role' in output) && !('content' in output)) {
    const { message, reasoning } = output as { message?: unknown; reasoning?: unknown }
    return typeof reasoning === 'string'
      ? { role: 'assistant', content: message, reasoning }
      : { role: 'assistant', content: message }
  }
  return output as Message
}

/** `tool_calls[].id` of an `llm` output; skips non-arrays and items without an id. */
export function toolCallIds(node: SpanNode): string[] {
  const output = node.output as { tool_calls?: unknown } | null
  const calls = Array.isArray(output?.tool_calls) ? output.tool_calls : []
  return calls.flatMap((call) => {
    const id = (call as { id?: unknown })?.id
    return typeof id === 'string' ? [id] : []
  })
}

export type CallPair = { llm?: SpanNode; tool?: SpanNode }

/**
 * Pair key. `tool_call_id` comes as the agent sent it and may repeat within a trace,
 * so pairs are made only within the same root turn.
 */
function callKey(root: SpanNode, id: string) {
  return `${root.span_id}\u0000${id}`
}

/**
 * Top of the parent chain; a span whose parent is
 * missing is a root (the root rule of `traceModel`).
 */
function rootOf(byId: Map<string, SpanNode>, node: SpanNode) {
  let current = node
  while (current.parent_span_id !== null) {
    const parent = byId.get(current.parent_span_id)
    if (!parent) break
    current = parent
  }
  return current
}

/** Pair of a tool call id in `node`, searched only within the same turn. */
export function pairedCall(model: TraceModel, node: SpanNode, id: string): CallPair | undefined {
  return model.calls.get(callKey(rootOf(model.byId, node), id))
}

/**
 * Link llm and tool by tool call id; when several spans share a key, the earliest wins.
 * This map is the screen's pair links; an unpaired side stays plain text.
 */
function callsOf(nodes: SpanNode[], byId: Map<string, SpanNode>) {
  const calls = new Map<string, CallPair>()
  const slot = (node: SpanNode, id: string) => {
    const key = callKey(rootOf(byId, node), id)
    const found = calls.get(key)
    if (found) return found
    const made: CallPair = {}
    calls.set(key, made)
    return made
  }
  for (const node of nodes) {
    if (node.kind === 'tool' && node.tool_call_id !== null) {
      const pair = slot(node, node.tool_call_id)
      pair.tool ??= node
    }
    if (node.kind === 'llm') {
      for (const id of toolCallIds(node)) {
        const pair = slot(node, id)
        pair.llm ??= node
      }
    }
  }
  return calls
}

/** Body sections; the sticky bar chips and fold state address sections by this key. */
export type SectionKey = 'error' | 'input' | 'output'

/**
 * Sections of this span: error only when present, input and output only for kinds that draw them.
 * step and unknown kinds are one raw chunk without sections.
 */
export function sectionsOf(node: SpanNode): SectionKey[] {
  const keys: SectionKey[] = []
  if (node.error !== null) keys.push('error')
  if (node.kind === 'llm') {
    if (node.input !== null) keys.push('input')
    if (replyMessageOf(node) !== null) keys.push('output')
  } else if (node.kind === 'turn' || isToolCall(node.kind)) {
    keys.push('input', 'output')
  }
  return keys
}

function ordered(roots: SpanNode[], children: Map<string, SpanNode[]>) {
  const out: SpanNode[] = []
  const walk = (nodes: SpanNode[]) => {
    for (const node of nodes) {
      out.push(node)
      walk(children.get(node.span_id) ?? [])
    }
  }
  walk(roots)
  return out
}

/**
 * Failed spans and their ancestors, so it reads which turn failed.
 * Failures of inherited spans belong to the original run and are not counted.
 */
export function failedAncestry(model: TraceModel): Set<string> {
  const keep = new Set<string>()
  for (const node of model.byId.values()) {
    if (node.ok !== false || isInherited(node)) continue
    let current: SpanNode | undefined = node
    while (current && !keep.has(current.span_id)) {
      keep.add(current.span_id)
      current = current.parent_span_id ? model.byId.get(current.parent_span_id) : undefined
    }
  }
  return keep
}

/**
 * Count on the failed-only button, disabled at 0;
 * inherited spans are not counted (`failedAncestry`).
 */
export function failedCount(nodes: SpanNode[]) {
  return nodes.filter((node) => node.ok === false && !isInherited(node)).length
}

/**
 * Rows to draw now: folded branches emit no children, and a filter emits only what it keeps.
 * Rows stay flat so depth shows only as indentation and the track origin stays aligned.
 */
export function visibleRows(
  model: TraceModel,
  open: ReadonlySet<string>,
  keep: ReadonlySet<string> | null,
) {
  const rows: { node: SpanNode; depth: number }[] = []
  const walk = (nodes: SpanNode[], depth: number) => {
    for (const node of nodes) {
      if (keep && !keep.has(node.span_id)) continue
      rows.push({ node, depth })
      if (open.has(node.span_id)) walk(model.children.get(node.span_id) ?? [], depth + 1)
    }
  }
  walk(model.roots, 0)
  return rows
}

/**
 * Chip color of a span kind, used by kind chips and message role chips.
 * Unknown kinds are neutral; they are something the screen does not know yet, not a warning.
 */
export function kindColor(kind: string): TagColor {
  if (kind === 'turn') return 'blue'
  if (kind === 'step') return 'amber'
  if (kind === 'llm') return 'teal'
  if (kind === 'tool') return 'green'
  // Claude Code session tool call kinds (server `claude_code_telemetry._tool_span`).
  if (kind === 'subagent') return 'orange'
  if (kind === 'skill') return 'amber'
  if (kind === 'mcp') return 'pink'
  // Hook runs; same color as mcp, but mcp is a Claude
  // Code session kind, so the two never share a trace.
  if (kind === 'hook') return 'pink'
  return 'gray'
}

/**
 * Whether the kind is a tool call; Claude Code sessions
 * split skills, MCP tools and subagent calls out of tool.
 */
export function isToolCall(kind: string) {
  return kind === 'tool' || kind === 'skill' || kind === 'mcp' || kind === 'subagent'
}

export function barClass(kind: string) {
  if (kind === 'turn') return 'bg-primary-line'
  if (kind === 'step') return 'bg-warn'
  if (kind === 'llm') return 'bg-primary'
  if (isToolCall(kind)) return 'bg-chart-2'
  // Red shades would look like failure (bg-crit), so hooks, a secondary span, are gray.
  if (kind === 'hook') return 'bg-muted-foreground'
  return 'bg-subtle'
}

/**
 * Bar color of truncated calls; step bars are already
 * warn, so a lighter chart orange sets them apart.
 */
export const LENGTH_CUT_BAR = 'bg-chart-3'

/**
 * Tooltip of the truncation mark; span attrs do not carry the limit, so no number is given.
 * A live binding that follows the language, so `TraceMinimap` reading it needs no change.
 */
export let LENGTH_CUT_TIP = ''

function translate() {
  LENGTH_CUT_TIP = i18n.t('trace.format.lengthCutTip')
}

translate()
i18n.on('languageChanged', translate)

/**
 * llm call whose response was cut at the output limit, judged
 * apart from call success; other stop reasons are not shown.
 */
export function isLengthCut(node: SpanNode) {
  return node.kind === 'llm' && node.attrs?.finish_reason === 'length'
}

/** Spans holding a truncated call, ancestors included so it shows in folded turns. */
export function lengthCutAncestry(model: TraceModel): Set<string> {
  const keep = new Set<string>()
  for (const node of model.byId.values()) {
    if (!isLengthCut(node)) continue
    let parent = node.parent_span_id ? model.byId.get(node.parent_span_id) : undefined
    while (parent && !keep.has(parent.span_id)) {
      keep.add(parent.span_id)
      parent = parent.parent_span_id ? model.byId.get(parent.parent_span_id) : undefined
    }
  }
  return keep
}

/** Attrs of a hook span; null when a key is missing or not text. */
export type HookAttrs = {
  point: string | null
  hook: string | null
  extension: string | null
  call_id: string | null
  outcome: string | null
}

export function hookAttrs(node: SpanNode): HookAttrs {
  const attrs = node.attrs ?? {}
  const text = (key: keyof HookAttrs) => {
    const value = attrs[key]
    return typeof value === 'string' ? value : null
  }
  return {
    point: text('point'),
    hook: text('hook'),
    extension: text('extension'),
    call_id: text('call_id'),
    outcome: text('outcome'),
  }
}

/** Hook outcomes shown next to the tree name: only runs that changed, blocked or failed. */
const MARKED_OUTCOMES = new Set(['changed', 'blocked', 'error'])

export function hookMark(node: SpanNode) {
  const { outcome } = hookAttrs(node)
  return node.kind === 'hook' && outcome && MARKED_OUTCOMES.has(outcome) ? outcome : null
}

/** Tree row name; hooks show only the hook name, with the hook point in the detail. */
export function rowName(node: SpanNode) {
  const name = node.kind === 'hook' ? (hookAttrs(node).hook ?? node.name) : node.name
  return name || node.span_id.slice(0, 8)
}

/**
 * Span name in a tooltip. The kind goes in front unless the name already starts with it (a step's
 * `step 2`); otherwise the kind shows twice, as in "step step 2" (#1849). A user span reads
 * `user step 1`.
 */
export function spanLabel(node: SpanNode) {
  return node.name === node.kind || node.name.startsWith(`${node.kind} `)
    ? node.name
    : `${node.kind} ${node.name}`
}

/**
 * Whether the span is a message built from an ATIF user or system step (#1849). It has no time
 * window of its own, so the time bars (minimap, the overview Timeline) leave it out; drawn, it
 * would put a bar on the tool lane that looks like a tool call. The message row a fork wrote at its
 * point (`fork_point`) is still drawn, as in older fork trials.
 */
export function isMessage(node: SpanNode) {
  return (node.kind === 'user' || node.kind === 'system') && !node.fork_point
}

/**
 * Duration; hooks finish under 1ms and `seconds` would show 0ms, so under 10ms uses one decimal.
 */
export function spanDuration(node: SpanNode) {
  const value = node.end - node.start
  if (node.kind !== 'hook' || value >= 0.01) return seconds(value)
  return `${(value * 1000).toFixed(1)}ms`
}

/** Turn containing the span, or null when none is found up to the root. */
export function turnOf(model: TraceModel, node: SpanNode): SpanNode | null {
  let current: SpanNode | undefined = node
  while (current) {
    if (current.kind === 'turn') return current
    current = current.parent_span_id ? model.byId.get(current.parent_span_id) : undefined
  }
  return null
}

/**
 * Call a hook wraps: the tool span with the same `call_id`, or the adjacent llm span under the
 * same parent for model points. turn and step points wrap no call.
 */
export function hookTarget(model: TraceModel, node: SpanNode): SpanNode | null {
  const { point, call_id: callId } = hookAttrs(node)
  if (!point) return null
  if (point.endsWith('_tool')) {
    if (!callId) return null
    return model.ordered.find((one) => one.kind === 'tool' && one.tool_call_id === callId) ?? null
  }
  if (!point.endsWith('_model')) return null
  const siblings = (
    node.parent_span_id ? (model.children.get(node.parent_span_id) ?? []) : model.roots
  ).filter((one) => one.kind === 'llm')
  if (point.startsWith('before_')) return siblings.find((one) => one.start >= node.end) ?? null
  return [...siblings].reverse().find((one) => one.end <= node.start) ?? null
}

export type Outcome = Pick<ProblemResult, 'resolved' | 'reward'> & { scoring: ScoreConfig }

/**
 * Outcome in the same words as the problem detail; trials
 * that could not be scored are not called failures.
 */
export function outcomeOf(trial: Outcome) {
  if (trial.reward === null)
    return { label: i18n.t('trace.format.stopped'), tone: 'bg-warn-weak text-warn' }
  const { status, tone } = gradedOf(trial.reward, trial.resolved, trial.scoring)
  return { label: status, tone: GRADED_PILL_TONES[tone] }
}
