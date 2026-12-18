import type { SpanStep } from '@/api/queries/rollouts'
import type { SpanNode } from '@/api/queries/runs'
import { replyMessageOf } from '@/routes/trace/format'

/**
 * Step of the side-by-side view: one model response (`llm`) and the tool calls it made.
 * `SpanNode.step` numbers match across inherited and continued parts, so sides pair by it.
 */
export type CompareStep = {
  /** Position for ordering and pairing; part comes first */
  key: number
  point: SpanStep
  llm: SpanNode | null
  tools: SpanNode[]
  /** User message the fork appended after this step */
  message: SpanNode | null
  /** Step whose tools show the call or result the fork edited at its branch point */
  edited: boolean
  /** Step inherited from the original run */
  inherited: boolean
}

export function stepKey(point: SpanStep) {
  return point.part * 1_000_000 + point.step_id
}

/**
 * Group spans into steps, leaving out spans without a step position (turns, subagents).
 * The fork's `fork_point` values replace that step's original call, and the added message goes on
 * the `forkedAt` step. The added message is either the point row (`fork_point`) or the user span
 * that span conversion made from the user step right after the point (#1849, harbor `spans.py`
 * `from_atif`). In the fork's first part that user step takes the number after the point
 * (`studio.fork.plan`).
 */
export function stepsOf(nodes: SpanNode[], forkedAt?: SpanStep | null): CompareStep[] {
  const steps = new Map<number, CompareStep & { pointTools: SpanNode[] }>()
  const stepAt = (point: SpanStep) => {
    const key = stepKey(point)
    let step = steps.get(key)
    if (!step) {
      step = {
        key,
        point,
        llm: null,
        tools: [],
        pointTools: [],
        message: null,
        edited: false,
        inherited: false,
      }
      steps.set(key, step)
    }
    return step
  }
  for (const node of nodes) {
    if (node.kind === 'user' && forkedAt && (node.fork_point || isAddedMessage(node, forkedAt))) {
      stepAt(forkedAt).message = node
      continue
    }
    if (!node.step || (node.kind !== 'llm' && node.kind !== 'tool')) continue
    const step = stepAt(node.step)
    if (node.inherited_from) step.inherited = true
    if (node.kind === 'llm') {
      if (!step.llm || (step.llm.fork_point && !node.fork_point)) step.llm = node
    } else if (node.fork_point) step.pointTools.push(node)
    else step.tools.push(node)
  }
  return [...steps.values()]
    .map(({ pointTools, ...step }) =>
      pointTools.length > 0 ? { ...step, tools: pointTools, edited: true } : step,
    )
    .filter((step) => step.llm !== null || step.tools.length > 0)
    .sort((a, b) => a.key - b.key)
}

function isAddedMessage(node: SpanNode, forkedAt: SpanStep) {
  return !node.inherited_from && node.step?.part === 0 && node.step.step_id === forkedAt.step_id + 1
}

function textOf(value: unknown): string {
  if (value === null || value === undefined) return ''
  return typeof value === 'string' ? value : JSON.stringify(value)
}

/** JSON arguments sent as a string are parsed; text that does not parse stays as is. */
function parsed(value: unknown): unknown {
  if (typeof value !== 'string' || !value.trimStart().startsWith('{')) return value
  try {
    return JSON.parse(value)
  } catch {
    return value
  }
}

const SHELL_KEYS = ['command', 'cmd', 'keystrokes']

/**
 * One-line tool call: the command text of shell tools (`command`, `cmd`, `keystrokes`),
 * otherwise the arguments as JSON.
 */
export function commandOf(tool: SpanNode): string {
  const input = parsed(tool.input)
  if (typeof input === 'string') return input
  if (input && typeof input === 'object' && !Array.isArray(input)) {
    const values = Object.values(input as Record<string, unknown>)
    if (values.length === 1 && typeof values[0] === 'string') return values[0]
    // One command text with only numeric or boolean arguments such as duration
    const entries = Object.entries(input as Record<string, unknown>)
    const [key, text] = entries.find(([, value]) => typeof value === 'string') ?? []
    const rest = entries.filter(([name]) => name !== key)
    if (
      key &&
      SHELL_KEYS.includes(key) &&
      rest.every(([, value]) => typeof value === 'number' || typeof value === 'boolean')
    )
      return text as string
  }
  return textOf(input)
}

export function resultOf(tool: SpanNode): string {
  if (tool.ok === false && tool.output == null) return tool.error ?? ''
  return textOf(tool.output)
}

export function replyOf(llm: SpanNode): string {
  const message = replyMessageOf(llm)
  return textOf(message?.content) || message?.reasoning || textOf(llm.output)
}

export type CallMark = 'common' | 'diffout' | 'uniq'

/**
 * Marks comparing each call after the branch with the other side: identical calls pair off,
 * then a matching command means a different result, otherwise it is only on this side.
 */
export function callMarks(mine: SpanNode[], other: SpanNode[]): Map<SpanNode, CallMark> {
  const marks = new Map<SpanNode, CallMark>()
  const pool = other.map((tool) => ({
    command: commandOf(tool),
    result: resultOf(tool),
    used: false,
  }))
  for (const tool of mine) {
    const same = pool.find(
      (one) => !one.used && one.command === commandOf(tool) && one.result === resultOf(tool),
    )
    if (same) {
      same.used = true
      marks.set(tool, 'common')
    }
  }
  for (const tool of mine) {
    if (marks.has(tool)) continue
    const sameCommand = pool.find((one) => !one.used && one.command === commandOf(tool))
    if (sameCommand) {
      sameCommand.used = true
      marks.set(tool, 'diffout')
    } else marks.set(tool, 'uniq')
  }
  return marks
}

export function stepFailed(step: CompareStep) {
  return step.tools.some((tool) => tool.ok === false) || step.llm?.ok === false
}

export function stepDuration(step: CompareStep) {
  const spans = [step.llm, ...step.tools].filter((node): node is SpanNode => node !== null)
  return Math.max(...spans.map((node) => node.end)) - Math.min(...spans.map((node) => node.start))
}

export function stepsCost(steps: CompareStep[]) {
  return steps.reduce((sum, step) => sum + (step.llm?.usage?.cost_usd ?? 0), 0)
}
