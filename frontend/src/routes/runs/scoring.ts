import type { ScoreConfig } from '@/api/queries/runs'
import i18n from '@/i18n'

/**
 * Rules for writing and coloring values from a dataset's score settings (`scoring`).
 * `metric` picks the view; range and unit alone shape Score values, so new datasets need no code.
 */

/** Whether the score is a pass rate; otherwise the Score view aggregates rewards as they are. */
export function isAccuracy(scoring: ScoreConfig) {
  return scoring.metric === 'accuracy'
}

/** Score heading; continuous scores are always Score, whatever the benchmark. */
export function scoreTitleOf(scoring: ScoreConfig) {
  return isAccuracy(scoring) ? 'Success rate' : 'Score'
}

/** Width up to the value that fills the bar; without an upper bound it fills at `bar_max`. */
function spanOf(scoring: ScoreConfig) {
  return (scoring.reward_max ?? scoring.bar_max) - scoring.reward_min
}

/**
 * Position within the range (0 to 1), used for bar length and color; values outside are clamped.
 */
export function scorePositionOf(scoring: ScoreConfig, value: number) {
  const span = spanOf(scoring)
  if (span <= 0) return 0
  return Math.min(1, Math.max(0, (value - scoring.reward_min) / span))
}

export type ScoreTone = 'good' | 'part' | 'crit'

/**
 * Three-band color: like the pass-rate view, 70% of
 * the range and up is green, 30% and below is red.
 */
export function scoreToneOf(scoring: ScoreConfig, value: number): ScoreTone {
  const position = scorePositionOf(scoring, value)
  return position >= 0.7 ? 'good' : position <= 0.3 ? 'crit' : 'part'
}

/** Classes for the three-band color on cells and bars. */
export const SCORE_FILL: Record<ScoreTone, string> = {
  good: 'bg-good',
  part: 'bg-warn',
  crit: 'bg-crit',
}

/** Classes for the three-band color on pills. */
export const SCORE_PILL: Record<ScoreTone, string> = {
  good: 'bg-good-weak text-good',
  part: 'bg-warn-weak text-warn',
  crit: 'bg-crit-weak text-crit',
}

/** Three-band color as a `StatusPill` tone. */
export const SCORE_STATUS_TONE: Record<ScoreTone, 'good' | 'warn' | 'crit'> = {
  good: 'good',
  part: 'warn',
  crit: 'crit',
}

/** Write a value in the dataset's unit: pt multiplies by 100, x is a multiple, raw is as is. */
export function formatScore(scoring: ScoreConfig, value: number) {
  switch (scoring.unit) {
    case 'pct':
      return `${(value * 100).toFixed(1)}%`
    case 'pt':
      return (value * 100).toFixed(1)
    case 'x':
      return `${value.toFixed(2)}×`
    case 'raw':
      return value.toFixed(2)
  }
}

/** Write the size of a difference in the same unit, without a sign; pass rates use %p. */
export function formatScoreAmount(scoring: ScoreConfig, size: number) {
  switch (scoring.unit) {
    case 'pct':
      return `${(size * 100).toFixed(1)}%p`
    case 'pt':
      return (size * 100).toFixed(1)
    case 'x':
      return `${size.toFixed(2)}×`
    case 'raw':
      return size.toFixed(2)
  }
}

/** Write the difference of two values in the same unit, always signed. */
export function formatScoreDelta(scoring: ScoreConfig, delta: number) {
  const sign = delta > 0 ? '+' : delta < 0 ? '−' : '±'
  return `${sign}${formatScoreAmount(scoring, Math.abs(delta))}`
}

/** Range for the tooltip; without an upper bound, "at least" the lower one. */
export function scoreRangeOf(scoring: ScoreConfig) {
  if (scoring.unit === 'pt') return '0 ~ 100'
  if (scoring.reward_max == null)
    return i18n.t('runs.scoring.atLeast', { min: formatScore(scoring, scoring.reward_min) })
  return `${formatScore(scoring, scoring.reward_min)} ~ ${formatScore(scoring, scoring.reward_max)}`
}

const AGGREGATION_KEY: Record<ScoreConfig['metric'], string> = {
  accuracy: 'runs.scoring.aggregationAccuracy',
  mean: 'runs.scoring.aggregationMean',
}

/**
 * Score tooltip, shaped `{method}. {aggregation}, range
 * {min} – {max}.`; the method is left out when unknown.
 */
export function scoreTipOf(scoring: ScoreConfig, method: string | null | undefined) {
  const rest = i18n.t('runs.scoring.tip', {
    aggregation: i18n.t(AGGREGATION_KEY[scoring.metric]),
    range: scoreRangeOf(scoring),
  })
  return method ? `${method}. ${rest}` : rest
}

/**
 * Write a standard deviation in the same unit: pt
 * multiplies by 100, the rest as is (no multiple sign).
 */
export function formatScoreSpread(scoring: ScoreConfig, value: number) {
  return scoring.unit === 'pt' || scoring.unit === 'pct'
    ? (value * 100).toFixed(1)
    : value.toFixed(2)
}

/**
 * Short value for narrow cells: integer pt, one decimal
 * for x, raw without the leading 0 (`.91`, `-.40`).
 */
export function formatScoreCell(scoring: ScoreConfig, value: number) {
  switch (scoring.unit) {
    case 'pct':
    case 'pt':
      return String(Math.round(value * 100))
    case 'x':
      return value.toFixed(1)
    case 'raw':
      return value.toFixed(2).replace(/^(-?)0\./, '$1.')
  }
}

/**
 * Continuous score settings of the compared Runs; Compare covers one taskset, so there is one kind.
 * null for pass rates, so the screen keeps the Success rate format.
 */
export function continuousScoringOf(runs: { scoring: ScoreConfig }[]) {
  const scoring = runs[0]?.scoring
  return scoring && !isAccuracy(scoring) ? scoring : null
}
