import type { Agent, Runtime } from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import type { RunSummary } from '@/api/queries/runs'
import i18n from '@/i18n'
import { asUtcDate } from '@/lib/date'
import { agentNameOf, scoreRatioOf, taskTotalOf } from '@/routes/runs/format'

/**
 * Values the Experiments list, header and Overview count from `GET /api/runs`.
 * A Run on screen is a run group (`variant_id`) of repeats; its forks are not counted.
 */

export type RepeatStatus = RunSummary['status']

export const STATUS_ORDER: RepeatStatus[] = ['completed', 'running', 'queued', 'failed', 'stopped']

export type StatusCounts = Record<RepeatStatus, number>

export type Variant = {
  id: string
  /** In creation order; k in #k is the index here + 1. */
  repeats: RunSummary[]
}

export function benchmarkRunsOf(runs: RunSummary[], experimentId: string) {
  return runs.filter((run) => run.kind === 'benchmark' && run.experiment_id === experimentId)
}

export function variantsOf(runs: RunSummary[]): Variant[] {
  const byId = new Map<string, RunSummary[]>()
  for (const run of runs) {
    const list = byId.get(run.variant_id) ?? []
    list.push(run)
    byId.set(run.variant_id, list)
  }
  const variants = [...byId].map(([id, repeats]) => ({
    id,
    repeats: repeats.sort((a, b) => a.created_at.localeCompare(b.created_at)),
  }))
  return variants.sort((a, b) => latestOf(b.repeats).localeCompare(latestOf(a.repeats)))
}

export function startOf(run: RunSummary) {
  return run.started_at ?? run.created_at
}

function latestOf(runs: RunSummary[]) {
  return runs.reduce((latest, run) => (startOf(run) > latest ? startOf(run) : latest), '')
}

export function repeatNumberOf(variant: Variant, run: RunSummary) {
  return variant.repeats.indexOf(run) + 1
}

export function countsOf(runs: RunSummary[]): StatusCounts {
  const counts: StatusCounts = { completed: 0, running: 0, queued: 0, failed: 0, stopped: 0 }
  for (const run of runs) counts[run.status] += 1
  return counts
}

export const isLive = (run: RunSummary) => run.status === 'running' || run.status === 'queued'
export const isFailed = (run: RunSummary) => run.status === 'failed' || run.status === 'stopped'

export function variantStatusOf(variant: Variant): RepeatStatus {
  const { repeats } = variant
  if (repeats.some(isLive)) return 'running'
  if (repeats.every((run) => run.status === 'stopped')) return 'stopped'
  if (repeats.every(isFailed)) return 'failed'
  return 'completed'
}

/**
 * Repeats Compare counts: finished ones, and failed ones whose only fault is unscored exceptions.
 * Repeats whose job failed have null `ungraded_trials` and are left out.
 */
export function isCounted(run: RunSummary) {
  return run.status === 'completed' || (run.status === 'failed' && (run.ungraded_trials ?? 0) > 0)
}

export function completedOf(variant: Variant) {
  return variant.repeats.filter((run) => run.status === 'completed')
}

export function mean(values: number[]) {
  return values.reduce((sum, value) => sum + value, 0) / values.length
}

export function sd(values: number[]) {
  if (values.length < 2) return 0
  const center = mean(values)
  return Math.sqrt(values.reduce((sum, v) => sum + (v - center) ** 2, 0) / (values.length - 1))
}

export function variantMeanOf(variant: Variant) {
  const done = completedOf(variant)
  return done.length === 0 ? null : mean(done.map(scoreRatioOf))
}

export function variantSdOf(variant: Variant) {
  return sd(completedOf(variant).map(scoreRatioOf))
}

/**
 * Grouping key by taskset; runs without a taskset group by dataset and task list.
 * Runs of a deleted taskset group by its name too, apart from manual runs of the same task list.
 */
export function tasksetKeyOf(run: RunSummary) {
  if (run.task_set_id) return run.task_set_id
  const scope = `${run.benchmark}:${run.subset}:${run.task_digest ?? ''}`
  return run.task_set_name ? `deleted:${run.task_set_name}:${scope}` : `manual:${scope}`
}

export function tasksetLabelOf(run: RunSummary, names: Map<string, string>) {
  if (run.task_set_id) return names.get(run.task_set_id) ?? run.task_set_id.slice(0, 8)
  if (run.task_set_name)
    return i18n.t('datasets.format.deletedTaskset', { name: run.task_set_name })
  return `${run.benchmark}:${run.subset} · ${taskTotalOf(run)} tasks (manual)`
}

/**
 * Shorten the sha256 digest in a manual taskset label
 * to 8 characters; the full digest overflows a line.
 */
export function shortTasksetLabel(label: string) {
  return label.replace(/(sha256:[0-9a-f]{8})[0-9a-f]+/, '$1')
}

export function tasksetsOf(runs: RunSummary[]) {
  const counts = new Map<string, number>()
  for (const run of runs) counts.set(tasksetKeyOf(run), (counts.get(tasksetKeyOf(run)) ?? 0) + 1)
  return [...counts].sort((a, b) => b[1] - a[1]).map(([key]) => key)
}

export function agentIdentityOf(agent: Pick<Agent, 'runtime' | 'repo' | 'branch'>) {
  return agent.repo ? `${agent.runtime} · ${agent.repo} @ ${agent.branch}` : agent.runtime
}

export function runtimeKindOf(runtime: Runtime) {
  if (runtime.requires_repo) return 'repo'
  return runtime.takes_version ? 'version' : 'runner image'
}

export function personOf(email: string | null | undefined) {
  return email ? email.split('@')[0] : ''
}

export function stampOf(timestamp: string) {
  const date = asUtcDate(timestamp)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function startedOf(run: RunSummary) {
  return stampOf(startOf(run))
}

export function pct(value: number) {
  return `${Math.round(value * 100)}%`
}

export function plural(n: number, word: string) {
  return `${word}${n === 1 ? '' : 's'}`
}

export function modelShortOf(model: string) {
  return model.split('/').at(-1) ?? model
}

export function versionOf(run: RunSummary) {
  return run.agent_git_sha ? run.agent_git_sha.slice(0, 7) : run.agent_ref
}

export function variantLabelOf(run: RunSummary) {
  const version = versionOf(run)
  const agent = version ? `${agentNameOf(run)} @ ${version}` : agentNameOf(run)
  return `${agent} · ${modelShortOf(run.model)}`
}

export function liveProgressOf(runs: RunSummary[]) {
  const live = runs.filter(isLive)
  const total = live.reduce((sum, run) => sum + taskTotalOf(run), 0)
  return total === 0 ? 0 : live.reduce((sum, run) => sum + run.done, 0) / total
}

export type ExperimentSummary = {
  experiment: Experiment
  runs: RunSummary[]
  variants: Variant[]
  agents: number
  counts: StatusCounts
  failed: number
  /** Owner and people who started Runs, owner first. */
  people: string[]
  models: string[]
  tasksets: string[]
  /** Best Run mean on the most used taskset; null without finished Runs. */
  best: number | null
  cost: number
  running: number
  queued: number
  progress: number
  /** Last start time; null without Runs. */
  last: string | null
  /** Score settings of the taskset behind `best`, used to format it; null without Runs. */
  bestScoring: RunSummary['scoring'] | null
}

export function summarize(experiment: Experiment, allRuns: RunSummary[]): ExperimentSummary {
  const runs = benchmarkRunsOf(allRuns, experiment.id)
  const variants = variantsOf(runs)
  const counts = countsOf(runs)
  const tasksets = tasksetsOf(runs)
  const main = tasksets[0]
  const means = variants
    .filter((variant) => tasksetKeyOf(variant.repeats[0]) === main)
    .map(variantMeanOf)
    .filter((value): value is number => value !== null)
  const starts = runs.map(startOf).sort()
  return {
    experiment,
    runs,
    variants,
    agents: new Set(runs.map((run) => run.agent_id).filter(Boolean)).size,
    counts,
    failed: counts.failed + counts.stopped,
    people: [...new Set([experiment.owner, ...runs.flatMap((run) => run.run_by ?? [])])],
    models: [...new Set(runs.map((run) => run.model))],
    tasksets,
    best: means.length === 0 ? null : Math.max(...means),
    cost: runs.reduce((sum, run) => sum + run.cost_usd, 0),
    running: counts.running,
    queued: counts.queued,
    progress: liveProgressOf(runs),
    last: starts.at(-1) ?? null,
    bestScoring: runs.find((run) => tasksetKeyOf(run) === main)?.scoring ?? null,
  }
}

export function isMine(summary: ExperimentSummary, email: string) {
  return summary.experiment.owner === email || summary.runs.some((run) => run.run_by === email)
}
