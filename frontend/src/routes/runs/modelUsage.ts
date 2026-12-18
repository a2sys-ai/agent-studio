import type { ModelUsage } from '@/api/queries/runs'
import i18n from '@/i18n'

/**
 * Serving model display shared by run detail, problem list, compare and trace.
 * Colors follow the model list each screen passes; runs with one serving model look as before.
 */

// The first model takes the `llm` bar color (chart-1), avoiding tool (chart-2) and step (warn).
// The second is chart-5, since blue and purple (chart-4) are hard to tell apart in bars.
const MODEL_BARS = ['bg-chart-1', 'bg-chart-5', 'bg-chart-4', 'bg-chart-3'] as const

/** Color of the share whose serving model is unknown. */
export const UNRECORDED_BAR = 'bg-subtle'

/** Name of the share whose serving model is unknown. */
export let UNRECORDED_LABEL = ''

/** Recorded serving models in name order; the unknown share (null) does not count as a model. */
export function recordedModels(usage: readonly ModelUsage[] | null | undefined): string[] {
  const names = new Set<string>()
  for (const row of usage ?? []) if (row.model !== null) names.add(row.model)
  return [...names].sort()
}

/** Whether there are two or more serving models, which turns on the per-model usage views. */
export function isMultiModel(usage: readonly ModelUsage[] | null | undefined) {
  return recordedModels(usage).length >= 2
}

/**
 * Color of a model; `models` is the list shared within the screen, so colors stay consistent there.
 */
export function modelBar(models: readonly string[], model: string | null) {
  if (model === null) return UNRECORDED_BAR
  const index = models.indexOf(model)
  return index < 0 ? UNRECORDED_BAR : MODEL_BARS[index % MODEL_BARS.length]
}

/**
 * Total `llm` calls; empty when any cell with a serving model has no count.
 * null in the unknown-model cell means calls missing from the trace, so nothing is added.
 */
export function callTotal(usage: readonly ModelUsage[] | null | undefined) {
  if (!usage) return null
  const counted = usage.filter((row) => row.model !== null || row.llm_calls != null)
  if (counted.length === 0 || counted.some((row) => row.llm_calls == null)) return null
  return counted.reduce((sum, row) => sum + (row.llm_calls ?? 0), 0)
}

/**
 * What shares count: call count shows the router's per-call choice, total tokens
 * (input plus output, cache included) show compute and cost.
 */
export type ShareBasis = 'calls' | 'tokens'

export let SHARE_BASES: { value: ShareBasis; label: string }[] = []

// Live bindings that follow the language, so the screens reading them need no change.
function translate() {
  UNRECORDED_LABEL = i18n.t('runs.modelUsage.unrecorded')
  SHARE_BASES = [
    { value: 'calls', label: i18n.t('runs.modelUsage.calls') },
    { value: 'tokens', label: i18n.t('runs.modelUsage.tokens') },
  ]
}

translate()
i18n.on('languageChanged', translate)

/** Total tokens of one cell; empty when both axes are unknown. */
export function totalTokens(row: ModelUsage) {
  if (row.tokens_input == null && row.tokens_output == null) return null
  return (row.tokens_input ?? 0) + (row.tokens_output ?? 0)
}

/** Amount one cell has under that basis. */
export function amountOf(row: ModelUsage, basis: ShareBasis) {
  return basis === 'calls' ? (row.llm_calls ?? null) : totalTokens(row)
}

/**
 * Shares per basis; none when the total is unknown or 0. Call totals follow `callTotal`.
 * Token totals include the unknown-model cell, so they match the KPI tokens.
 */
export function sharesOf(
  usage: readonly ModelUsage[],
  basis: ShareBasis,
): Map<string | null, number> | null {
  const counted = usage.filter((row) => amountOf(row, basis) != null)
  const total =
    basis === 'calls'
      ? callTotal(usage)
      : counted.reduce((sum, row) => sum + (amountOf(row, basis) ?? 0), 0)
  if (!total) return null
  return new Map(counted.map((row) => [row.model, amountOf(row, basis)! / total]))
}

const USAGE_AXES = [
  'tokens_input',
  'tokens_output',
  'tokens_cached',
  'cost_usd',
  'llm_calls',
] as const

/**
 * Sum shares per model across runs, as Compare groups hold several runs.
 * Empty if any run's shares are unknown; call counts follow the rule of `callTotal`.
 */
export function mergedUsage(lists: readonly (readonly ModelUsage[] | null | undefined)[]) {
  if (lists.length === 0 || lists.some((list) => !list)) return null
  const merged = new Map<string | null, ModelUsage>()
  const uncounted = new Set<string>()
  for (const row of lists.flatMap((list) => list ?? [])) {
    if (row.model !== null && row.llm_calls == null) uncounted.add(row.model)
    const into = merged.get(row.model) ?? {
      model: row.model,
      tokens_input: null,
      tokens_output: null,
      tokens_cached: null,
      cost_usd: null,
      llm_calls: null,
    }
    for (const axis of USAGE_AXES) {
      const value = row[axis]
      if (value != null) into[axis] = (into[axis] ?? 0) + value
    }
    merged.set(row.model, into)
  }
  for (const model of uncounted) merged.get(model)!.llm_calls = null
  // Same order the server returns: by model name, unknown share last.
  return [...merged.values()].sort((left, right) =>
    left.model === null ? 1 : right.model === null ? -1 : left.model.localeCompare(right.model),
  )
}
