import type { RunSummary } from '@/api/queries/runs'

/**
 * Addresses of the Run (run group, `variant_id`), repeat, Problem and Fork screens.
 * Repeats are addressed by row id, since the number (#k) depends on creation order.
 */

export type ProblemTab = 'overview' | 'evaluation' | 'trace' | 'runlog' | 'files'
export type ForkTab = 'overview' | 'trace'

export function runPath(experimentId: string, variantId: string) {
  return `/experiments/${experimentId}/runs/${variantId}`
}

export function repeatPath(experimentId: string, variantId: string, runId: string) {
  return `${runPath(experimentId, variantId)}/repeats/${runId}`
}

/**
 * A task is `<org>/<task>` and contains a slash, so it
 * is wrapped as one segment for the router to decode.
 */
export function problemPath(
  run: Pick<RunSummary, 'id' | 'experiment_id' | 'variant_id'>,
  task: string,
  tab: ProblemTab = 'overview',
) {
  const base = `${repeatPath(run.experiment_id, run.variant_id, run.id)}/problems/${encodeURIComponent(task)}`
  return tab === 'overview' ? base : `${base}/${tab}`
}

export function forkPath(experimentId: string, forkRunId: string, tab: ForkTab = 'overview') {
  const base = `/experiments/${experimentId}/forks/${forkRunId}`
  return tab === 'overview' ? base : `${base}/trace`
}

export function pathOfRun(run: Pick<RunSummary, 'id' | 'kind' | 'experiment_id' | 'variant_id'>) {
  return run.kind === 'fork'
    ? forkPath(run.experiment_id, run.id)
    : repeatPath(run.experiment_id, run.variant_id, run.id)
}
