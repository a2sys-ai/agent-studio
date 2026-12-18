import type {
  AnalysisCause,
  ProblemDetail,
  ProblemResult,
  ScoreConfig,
  TrialProgress,
} from '@/api/queries/runs'
import { asUtcDate } from '@/lib/date'
import { gradedOf, type GradedTone, taskName } from '@/routes/runs/format'
import { isAccuracy } from '@/routes/runs/scoring'

/**
 * State of one problem. `scored` is a scored problem in a dataset not split into pass and fail;
 * its reward and `ProblemStatus.tone` describe the result.
 */
export type ProblemState =
  'resolved' | 'failed' | 'scored' | 'stopped' | 'running' | 'queued' | 'notrun'

export const STATE_LABEL: Record<ProblemState, string> = {
  resolved: 'resolved',
  failed: 'failed',
  scored: 'scored',
  stopped: 'stopped',
  running: 'running',
  queued: 'queued',
  notrun: 'not run',
}

export type ProblemStatus = {
  state: ProblemState
  label: string
  /** Three-band color of a `scored` problem; null for other states. */
  tone: GradedTone | null
}

function status(state: ProblemState): ProblemStatus {
  return { state, label: STATE_LABEL[state], tone: null }
}

/**
 * State of a scored problem, worded by `gradedOf` on both the problem list and problem screen.
 * Without a score the trial never reached scoring, so it is stopped rather than failed.
 */
export function gradedStatus(
  reward: number | null | undefined,
  resolved: boolean,
  scoring: ScoreConfig,
): ProblemStatus {
  if (reward == null) return status('stopped')
  const graded = gradedOf(reward, resolved, scoring)
  if (isAccuracy(scoring))
    return { state: resolved ? 'resolved' : 'failed', label: graded.status, tone: null }
  return { state: 'scored', label: graded.status, tone: graded.tone }
}

/**
 * State read from the task's progress line in a running
 * run; without a line its turn has not come yet.
 */
export function liveStatus(trial: TrialProgress | undefined, scoring: ScoreConfig): ProblemStatus {
  if (!trial) return status('queued')
  if (trial.phase === 'done') {
    // Progress lines do not say pass or fail, so use the
    // dataset's pass threshold (server `ScoreConfig.passes`).
    const threshold = scoring.pass_threshold
    const passed = trial.reward != null && threshold != null && trial.reward >= threshold
    return gradedStatus(trial.reward, passed, scoring)
  }
  if (trial.phase === 'cancelled') return status('stopped')
  return status('running')
}

/**
 * State in a finished run: from the problem's line in per-problem results when there is no detail.
 * A task missing from the results never ran; with neither available yet, the state stays undecided.
 */
export function finishedStatus(
  problem: ProblemDetail | null | undefined,
  results: ProblemResult[] | undefined,
  task: string,
  scoring: ScoreConfig,
): ProblemStatus | null {
  if (problem) return gradedStatus(problem.reward, problem.resolved, scoring)
  const row = results?.find((one) => sameTask(one.task, task))
  if (row) return gradedStatus(row.reward, row.resolved, scoring)
  if (results) return status('notrun')
  return null
}

/** Output tasks are `<suite>/<task>` while sets hold only the last segment, so match on that. */
export function sameTask(a: string, b: string) {
  return taskName(a) === taskName(b)
}

export function secondsOf(problem: Pick<ProblemDetail, 'started_at' | 'finished_at'> | null) {
  if (!problem?.started_at || !problem.finished_at) return null
  return Math.round(
    (asUtcDate(problem.finished_at).getTime() - asUtcDate(problem.started_at).getTime()) / 1000,
  )
}

export function clock(seconds: number) {
  const whole = Math.round(seconds)
  if (whole < 60) return `${whole}s`
  return `${Math.floor(whole / 60)}m ${String(whole % 60).padStart(2, '0')}s`
}

export function median(values: number[]) {
  if (values.length === 0) return null
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

/** Turn count of one problem, summing calls per serving model; null without a record. */
export function turnsOf(result: Pick<ProblemResult, 'model_usage' | 'llm_calls'> | undefined) {
  // The per-trial call count recorded at the end comes
  // first; per-model shares exist only for multi-model runs.
  if (result?.llm_calls != null) return result.llm_calls
  const usage = result?.model_usage
  if (!usage || usage.every((one) => one.llm_calls == null)) return null
  return usage.reduce((sum, one) => sum + (one.llm_calls ?? 0), 0)
}

/**
 * Readable names of cause labels. An exhaustive map keyed by the generated type, so tsc fails here
 * when the backend adds a label.
 */
export const CAUSE_LABEL: Record<AnalysisCause, string> = {
  harness_error: 'harness error',
  provider_error: 'provider error',
  environment_error: 'environment error',
  memory_exhausted: 'memory exhausted',
  disk_exhausted: 'disk exhausted',
  context_exhausted: 'context exhausted',
  budget_exhausted: 'budget exhausted',
  tool_failure: 'tool failure',
  loop_stall: 'loop stall',
  wrong_fix: 'wrong fix',
  task_defect: 'task defect',
  unknown: 'unknown',
}
