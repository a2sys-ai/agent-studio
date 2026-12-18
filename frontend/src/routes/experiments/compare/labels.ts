import type { PrimaryMetric } from '@/api/queries/compareReports'
import type { CompareGroup } from '@/api/queries/insights'
import i18n from '@/i18n'
import { TRIAL_METRIC, type TrialMetric } from '@/routes/insights/compare/format'

export const SUB = 'text-xs text-muted-foreground'

type Verdict = NonNullable<NonNullable<CompareGroup['success_delta']>['verdict']>

export const VERDICT_BUTTON = {
  better: 'success',
  worse: 'warning',
  uncertain: 'secondary',
  limited: 'secondary',
} as const satisfies Record<Verdict, string>

/** Only metrics with a better direction state it. `score` is a continuous Score delta. */
export function deltaWhy(
  metric: TrialMetric | 'success' | 'score',
  verdict: Verdict | null | undefined,
) {
  const lead =
    metric === 'success' || metric === 'score'
      ? ''
      : TRIAL_METRIC[metric].better === null
        ? i18n.t('experiments.compareLabels.noBetter')
        : TRIAL_METRIC[metric].better === 'lower'
          ? i18n.t('experiments.compareLabels.lowerBetter')
          : ''
  const spread =
    verdict === 'limited'
      ? i18n.t(
          metric === 'score'
            ? 'experiments.compareLabels.limitedScore'
            : 'experiments.compareLabels.limitedSuccess',
        )
      : verdict === 'uncertain'
        ? i18n.t('experiments.compareLabels.withinSpread')
        : verdict
          ? i18n.t('experiments.compareLabels.outsideSpread')
          : ''
  return (lead + spread).trim()
}

export const REPORT_METRIC: Record<PrimaryMetric, string> = {
  success_rate: 'Success / attempts',
  cost_usd: 'Avg cost per task',
  tokens_input: 'Input tokens',
  tokens_output: 'Output tokens',
  cache_hit_rate: 'Cache hit rate',
  tool_calls: 'Tool calls',
  llm_calls: 'LLM calls',
  input_per_call: 'Input tokens per call',
}

/** The success metric is called Score in continuous score compares. */
export function reportMetricLabel(metric: PrimaryMetric, continuous: boolean) {
  return metric === 'success_rate' && continuous ? 'Score' : REPORT_METRIC[metric]
}

const usd = (v: number) => (Math.abs(v) >= 1 ? v.toFixed(2) : String(Number(v.toPrecision(3))))
const kilo = (v: number) =>
  v >= 1e6
    ? `${(v / 1e6).toFixed(2)}M`
    : v >= 1000
      ? `${(v / 1000).toFixed(1)}k`
      : String(Math.round(v))
const thousands = (m: number) => `${(m / 1000).toFixed(1)}k`
const fixed = (v: number) => v.toFixed(1)

/** `delta` formats an unsigned magnitude. */
export const METRIC_TEXT: Record<
  TrialMetric,
  { value: (v: number) => string; delta: (m: number) => string }
> = {
  cost_usd: { value: (v) => `$${v.toFixed(3)}`, delta: (m) => `$${usd(m)}` },
  tokens_input: { value: kilo, delta: thousands },
  tokens_output: { value: kilo, delta: thousands },
  cache_hit_rate: {
    value: (v) => `${Math.round(v * 100)}%`,
    delta: (m) => `${(m * 100).toFixed(1)}%p`,
  },
  tool_calls: { value: fixed, delta: fixed },
  llm_calls: { value: fixed, delta: fixed },
  input_per_call: { value: kilo, delta: thousands },
}
