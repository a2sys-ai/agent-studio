import type { CompareGroup, ConditionAxis, GroupCondition } from '@/api/queries/insights'
import i18n from '@/i18n'
import { compact, percent } from '@/routes/runs/format'

type Delta = NonNullable<CompareGroup['success_delta']>
type Verdict = NonNullable<Delta['verdict']>

/** Success rate delta in %p, always signed so the direction reads without color. */
export function pointsOf(value: number | null | undefined) {
  if (value === null || value === undefined) return '—'
  const points = value * 100
  return `${points >= 0 ? '+' : '−'}${Math.abs(points).toFixed(1)}%p`
}

/**
 * Numerator of a success rate, which is the score sum over planned attempts. For mean-reward
 * scoring it is a reward sum, so the pass count (`resolved`) would not match the result.
 */
export function successPointsText(points: number) {
  const whole = Math.round(points)
  return Math.abs(points - whole) < 1e-9 ? String(whole) : points.toFixed(2)
}

export type TrialMetric = CompareGroup['trial_metrics'][number]['metric']
type Format = (value: number | null | undefined) => string

// Fixed decimals keep the digits of a column aligned.
const amount = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
})

function plain(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : amount.format(value)
}

/** Below a thousand the value is an average, so it keeps one decimal. */
function tokenAmount(value: number | null | undefined) {
  if (value === null || value === undefined) return '—'
  return Math.abs(value) >= 1_000 ? compact(value) : amount.format(value)
}

function signed(format: Format): Format {
  return (value) => {
    if (value === null || value === undefined) return '—'
    return `${value >= 0 ? '+' : '−'}${format(Math.abs(value))}`
  }
}

function ratio(value: number | null | undefined) {
  return percent(value ?? null)
}

/** Which direction is better; null for metrics with no better direction. */
export type Better = 'higher' | 'lower' | null

export function toneOf(delta: number, better: Better) {
  if (better === null || delta === 0) return undefined
  return delta > 0 === (better === 'higher') ? 'font-semibold text-good' : 'font-semibold text-warn'
}

/** The arrow marks the better direction; call counts have none. */
export const TRIAL_METRIC: Record<
  TrialMetric,
  { label: string; hint: string; format: Format; delta: Format; better: Better }
> = {
  cost_usd: {
    label: 'Avg cost per task ↓',
    get hint() {
      return i18n.t('insights.compareFormat.costHint')
    },
    format: averageCostOf,
    delta: signedCostOf,
    better: 'lower',
  },
  tokens_input: {
    label: 'Input tokens ↓',
    get hint() {
      return i18n.t('insights.compareFormat.inputTokensHint')
    },
    format: tokenAmount,
    delta: signed(tokenAmount),
    better: 'lower',
  },
  tokens_output: {
    label: 'Output tokens ↓',
    get hint() {
      return i18n.t('insights.compareFormat.outputTokensHint')
    },
    format: tokenAmount,
    delta: signed(tokenAmount),
    better: 'lower',
  },
  cache_hit_rate: {
    label: 'Cache hit rate ↑',
    get hint() {
      return i18n.t('insights.compareFormat.cacheHitHint')
    },
    format: ratio,
    delta: pointsOf,
    better: 'higher',
  },
  tool_calls: {
    label: 'Tool calls',
    get hint() {
      return i18n.t('insights.compareFormat.toolCallsHint')
    },
    format: plain,
    delta: signed(plain),
    better: null,
  },
  llm_calls: {
    label: 'LLM calls',
    get hint() {
      return i18n.t('insights.compareFormat.llmCallsHint')
    },
    format: plain,
    delta: signed(plain),
    better: null,
  },
  input_per_call: {
    label: 'Input tokens per call',
    get hint() {
      return i18n.t('insights.compareFormat.inputPerCallHint')
    },
    format: tokenAmount,
    delta: signed(tokenAmount),
    better: null,
  },
}

/** Convert screen text such as `55.0%` or `−6.7%p` to TeX. */
export function texOf(text: string) {
  return text
    .replaceAll('−', '-')
    .replaceAll('%p', '\\%\\mathrm{p}')
    .replace(/(?<!\\)%/g, '\\%')
}

export function runCountOf(count: number) {
  return count === 1 ? '1 run' : `${count} runs`
}

/** Values under a cent keep three significant digits so they do not read as free. */
export function averageCostOf(value: number | null | undefined) {
  if (value === null || value === undefined) return '—'
  const shown = Math.abs(value) >= 1 ? value.toFixed(2) : Number(value.toPrecision(3)).toString()
  return `$${shown}`
}

export function signedCostOf(value: number | null | undefined) {
  if (value === null || value === undefined) return '—'
  return `${value >= 0 ? '+' : '−'}${averageCostOf(Math.abs(value))}`
}

/** `format` gives the unit for continuous score compares. */
export function intervalOf(delta: Delta, format: (value: number) => string = pointsOf) {
  if (
    delta.low === null ||
    delta.low === undefined ||
    delta.high === null ||
    delta.high === undefined
  )
    return null
  const level = Number(((delta.level ?? 0) * 100).toFixed(1))
  return `${level}% ${format(delta.low)} ~ ${format(delta.high)}`
}

export const VERDICT_LABEL: Record<Verdict, string> = {
  better: 'Better',
  worse: 'Worse',
  uncertain: 'Uncertain',
  limited: 'Limited',
}

export const VERDICT_HINT: Record<Verdict, string> = {
  get better() {
    return i18n.t('insights.compareFormat.betterHint')
  },
  get worse() {
    return i18n.t('insights.compareFormat.worseHint')
  },
  get uncertain() {
    return i18n.t('insights.compareFormat.uncertainHint')
  },
  get limited() {
    return i18n.t('insights.compareFormat.limitedHint')
  },
}

/** `scored` marks a continuous score compare, whose Limited hint speaks of scores. */
export function verdictHintOf(verdict: Verdict, scored: boolean) {
  return scored && verdict === 'limited'
    ? i18n.t('insights.compareFormat.limitedScoreHint')
    : VERDICT_HINT[verdict]
}

export const AXIS_LABEL: Record<ConditionAxis, string> = {
  model: 'Model',
  agent: 'Agent',
  harness: 'Harness',
  agent_options: 'Agent options',
  config: 'Config',
}

/** Condition badge against the baseline. Unrecorded axes are never called a Match. */
export function conditionBadgeOf({ differs, unknown }: GroupCondition) {
  const names = (axes: ConditionAxis[]) => axes.map((axis) => AXIS_LABEL[axis]).join(', ')
  const unrecorded = unknown.length
    ? i18n.t('insights.compareFormat.unrecorded', { axes: names(unknown) })
    : ''
  if (differs.length > 1)
    return {
      label: `Differs · ${names(differs)}`,
      tone: 'warn',
      hint: `${i18n.t('insights.compareFormat.differsMany', { count: differs.length, axes: names(differs) })}${unrecorded}`,
    } as const
  if (differs.length === 1)
    return {
      label: names(differs),
      tone: 'muted',
      hint: `${i18n.t('insights.compareFormat.differsOne', { axes: names(differs) })}${unrecorded}`,
    } as const
  if (unknown.length)
    return {
      label: `Not recorded · ${names(unknown)}`,
      tone: 'muted',
      hint: i18n.t('insights.compareFormat.notRecorded', { axes: names(unknown) }),
    } as const
  return {
    label: 'Match',
    tone: 'good',
    hint: i18n.t('insights.compareFormat.match'),
  } as const
}

export const WITHHELD_HINT: Record<CompareGroup['withheld'][number], string> = {
  get fetch_failed() {
    return i18n.t('insights.compareFormat.fetchFailed')
  },
  get plan_unknown() {
    return i18n.t('insights.compareFormat.planUnknown')
  },
  get no_runs() {
    return i18n.t('insights.compareFormat.noRuns')
  },
}

/** Keyed by the server's Run column names. */
export const FIELD_LABEL: Record<string, string> = {
  provider: 'Provider',
  model: 'Model',
  agent: 'Agent',
  agent_ref: 'Agent ref',
  agent_git_sha: 'Commit',
  harness_selection: 'Harness selection',
  config_specs: 'Config specs',
  agent_options: 'Agent options',
  harbor_version: 'Harbor',
  config: 'Config',
  config_sha: 'Config SHA',
  n_concurrent_trials: 'Concurrency',
  agent_log_level: 'Log level',
  timeout_multiplier: 'Timeout multiplier',
}
