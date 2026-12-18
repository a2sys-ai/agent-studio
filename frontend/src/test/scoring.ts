import type { ScoreConfig } from '@/api/queries/runs'

/** The same values as `ACCURACY` and `SCORE_CONFIGS` in the server's `models/scoring.py`. */
export const ACCURACY: ScoreConfig = {
  metric: 'accuracy',
  reward_min: 0,
  reward_max: 1,
  pass_threshold: 1,
  bar_max: 1,
  unit: 'pct',
}

export const REVIEWBENCH: ScoreConfig = {
  metric: 'mean',
  reward_min: 0,
  reward_max: 1,
  pass_threshold: 1,
  bar_max: 1,
  unit: 'pt',
}

export const ALGOTUNE: ScoreConfig = {
  metric: 'mean',
  reward_min: 1,
  reward_max: null,
  pass_threshold: null,
  bar_max: 4,
  unit: 'x',
}

export const SLDBENCH: ScoreConfig = {
  metric: 'mean',
  reward_min: -1,
  reward_max: 1,
  pass_threshold: 1,
  bar_max: 1,
  unit: 'raw',
}
