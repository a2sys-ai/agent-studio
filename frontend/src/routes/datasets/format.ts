import type {
  Dataset,
  DatasetStats,
  DatasetTask,
  SolveStat,
  TaskStats,
} from '@/api/queries/catalog'
import type { RunSummary } from '@/api/queries/runs'
import type { TaskSetSummary } from '@/api/queries/taskSets'
import i18n from '@/i18n'
import { asUtcDate } from '@/lib/date'
import { pct, tasksetKeyOf } from '@/routes/experiments/stats'
import { scoreRatioOf } from '@/routes/runs/format'

export const SOURCE_LABEL: Record<Dataset['source'], string> = {
  registry: 'Harbor registry',
  hub: 'Harbor Hub',
  inhouse: 'Custom',
}

export type DatasetTab = 'about' | 'tasks' | 'tasksets' | 'usage' | 'manage'

export type Difficulty = 'easy' | 'medium' | 'hard'
export const DIFFICULTIES: Difficulty[] = ['easy', 'medium', 'hard']

export type TaskSort = 'name' | 'resolved' | 'cost' | 'time'

/** Falls back to the registry name for an empty Title, and to registry.json's description. */
export const titleOf = (d: Pick<Dataset, 'title' | 'name'>) => d.title || d.name
export const descriptionOf = (d: Pick<Dataset, 'description' | 'registry_description'>) =>
  d.description || d.registry_description

export const shortVersion = (version: string) =>
  version.length > 14 ? `${version.slice(0, 14)}…` : version

/** A taskset's version can be empty; catalog versions are always strings. */
export function belongsTo(set: TaskSetSummary, name: string, version: string): boolean {
  return set.dataset === name && (set.dataset_version ?? '') === version
}

/** `27m 57s` under an hour, `1h 05m` from an hour on. */
export function taskDuration(seconds: number) {
  const s = Math.round(seconds)
  if (s >= 3600)
    return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`
  if (s >= 60) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`
  return `${s}s`
}

export const taskUsd = (usd: number) => `$${usd.toFixed(3)}`

export const envDuration = (seconds: number) =>
  seconds % 3600 === 0 ? `${seconds / 3600}h` : `${Math.round(seconds / 60)}m`

export const envGb = (mb: number) => `${+(mb / 1024).toFixed(1)} GB`

/** Network of a task. The server treats a missing declaration as public; unread tasks are null. */
export function networkOf(mode: string | null): 'Public' | 'No network' | null {
  if (mode === null) return null
  return mode === 'public' ? 'Public' : 'No network'
}

/** Network summary of a dataset, counting tasks that are not public. */
export function datasetNetworkText(tasks: DatasetTask[] | undefined) {
  const known = (tasks ?? []).filter((t) => t.network_mode !== null)
  if (!tasks?.length || !known.length) return i18n.t('datasets.format.networkUnknown')
  const restricted = known.filter((t) => t.network_mode !== 'public').length
  return restricted ? `No network ${restricted} / ${tasks.length}` : 'All public'
}

export const hasMetadata = (tasks: DatasetTask[] | undefined) =>
  (tasks ?? []).some((t) => t.difficulty !== null || t.category !== null)

export function difficultyCounts(tasks: Pick<DatasetTask, 'difficulty'>[]) {
  const counts: Record<Difficulty, number> = { easy: 0, medium: 0, hard: 0 }
  for (const t of tasks)
    if (t.difficulty && t.difficulty in counts) counts[t.difficulty as Difficulty] += 1
  return counts
}

/** Task count per category, largest first. */
export function categoryCounts(tasks: Pick<DatasetTask, 'category'>[]): [string, number][] {
  const counts = new Map<string, number>()
  for (const t of tasks) if (t.category) counts.set(t.category, (counts.get(t.category) ?? 0) + 1)
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
}

export const rateOf = (stat: TaskStats | undefined) =>
  stat && stat.attempts > 0 ? stat.solved / stat.attempts : null

export function rateTone(rate: number): 'good' | 'warn' | 'crit' {
  if (rate >= 0.7) return 'good'
  if (rate <= 0.3) return 'crit'
  return 'warn'
}

/** Sort order on screen; tasks without records go last in every order. */
export function sortTasks<T extends { name: string }>(
  tasks: T[],
  stats: Map<string, TaskStats>,
  sort: TaskSort,
): T[] {
  const byName = (a: T, b: T) => a.name.localeCompare(b.name)
  if (sort === 'name') return [...tasks].sort(byName)
  const key = (t: T): number | null => {
    const s = stats.get(t.name)
    if (sort === 'resolved') return rateOf(s)
    if (sort === 'cost') return s?.solve_cost?.avg ?? null
    return s?.solve_time?.avg ?? null
  }
  const sign = sort === 'resolved' ? 1 : -1
  return [...tasks].sort((a, b) => {
    const x = key(a)
    const y = key(b)
    if (x === null || y === null) return x === y ? byName(a, b) : x === null ? 1 : -1
    return (x - y) * sign || byName(a, b)
  })
}

export type StatCellText = { avg: string; range: string } | { empty: string }

/**
 * Solve cell of the table: empty with a reason when there is no solve record or no reported cost.
 */
export function solveCellOf(stat: TaskStats | undefined, kind: 'cost' | 'time'): StatCellText {
  if (!stat?.solved) return { empty: i18n.t('datasets.format.noSolve') }
  const value: SolveStat | null = kind === 'cost' ? stat.solve_cost : stat.solve_time
  const format = kind === 'cost' ? taskUsd : taskDuration
  if (!value)
    return {
      empty: i18n.t(kind === 'cost' ? 'datasets.format.noCost' : 'datasets.format.noSolve'),
    }
  return { avg: format(value.avg), range: `${format(value.min)} – ${format(value.max)}` }
}

/** First free name in the order -copy, -copy2, -copy3. */
export function duplicateName(name: string, taken: Iterable<string>) {
  const names = new Set(taken)
  let candidate = `${name}-copy`
  for (let k = 2; names.has(candidate); k += 1) candidate = `${name}-copy${k}`
  return candidate
}

/** Experiments of the Runs that used these tasksets, each once. */
export function experimentsOf(sets: TaskSetSummary[]) {
  const found = new Map<string, string>()
  for (const set of sets) for (const e of set.experiments) found.set(e.id, e.name)
  return [...found].map(([id, name]) => ({ id, name }))
}

/** Finished Run with the highest Score. */
export function bestRunOf(runs: RunSummary[]) {
  let best: { run: RunSummary; score: number } | null = null
  for (const run of runs) {
    if (run.status !== 'completed' || run.done === 0) continue
    const score = scoreRatioOf(run)
    if (!best || score > best.score) best = { run, score }
  }
  return best
}

const UNFETCHED = {
  '': ['datasets.format.loading', 'datasets.format.loadFailed'],
  tasksets: ['datasets.format.tasksetsLoading', 'datasets.format.tasksetsLoadFailed'],
  runs: ['datasets.format.runsLoading', 'datasets.format.runsLoadFailed'],
  stats: ['datasets.format.statsLoading', 'datasets.format.statsLoadFailed'],
} as const

/** Text for a query that was not received, so it is not shown as 0 or none (docs/architecture/frontend.md). */
export function unfetchedText(failed: boolean, list: keyof typeof UNFETCHED = '') {
  return i18n.t(UNFETCHED[list][failed ? 1 : 0])
}

export const benchmarkRuns = (runs: RunSummary[] | undefined) =>
  (runs ?? []).filter((run) => run.kind === 'benchmark')

type RunRef = { id: string; variant_id: string; run_name: string | null }

/** Run name and repeat number; run_id when there is no name. */
export function runLabelOf(ref: RunRef, runs: RunSummary[]) {
  const { name, repeat } = runNameOf(ref, runs)
  return repeat ? `${name} #${repeat}` : name
}

/** Name and repeat number separately; the repeat number is 0 when unknown. */
export function runNameOf(ref: RunRef, runs: RunSummary[]) {
  const repeats = runs
    .filter((run) => run.variant_id === ref.variant_id)
    .sort((a, b) => a.created_at.localeCompare(b.created_at))
  const repeat = repeats.findIndex((run) => run.id === ref.id) + 1
  const stored = ref.run_name ?? runs.find((run) => run.id === ref.id)?.run_id ?? ref.id.slice(0, 8)
  // The server stores repeated batches as `name · #k` (`_repeat_name`); the number shows apart.
  // Without a repeat number, the stored name is the only identifier, so keep it.
  const name = repeat ? stored.replace(/ · #\d+$/, '') : stored
  return { name, repeat }
}

/** `MM/DD`. */
export function monthDay(timestamp: string) {
  const date = asUtcDate(timestamp)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}/${pad(date.getDate())}`
}

/** Stats by task name; the server uses the same names as the task list. */
export function statsByTask(stats: TaskStats[] | undefined) {
  return new Map((stats ?? []).map((s) => [s.task, s]))
}

/**
 * Sample tasks: one each of easy, medium and hard when metadata allows, otherwise the first three.
 */
export function sampleTasks(tasks: DatasetTask[]) {
  const pick = (['easy', 'medium', 'hard'] as const)
    .map((d) => tasks.find((t) => t.difficulty === d))
    .filter((t): t is DatasetTask => Boolean(t))
  return pick.length === 3 ? pick : tasks.slice(0, 3)
}

/** Which Runs the Best score came from, so a partial taskset does not pass as the whole dataset. */
export function bestLineOf(
  stats: DatasetStats | null | undefined,
  dataset: Dataset,
  runs: RunSummary[] | undefined,
) {
  const best = stats?.best
  if (!best) return null
  const n = best.task_count ?? best.done
  const scope = best.task_set_name
    ? i18n.t('datasets.format.bestScopeTaskset', {
        taskset: best.task_set_name,
        done: n,
        total: dataset.task_count,
      })
    : i18n.t('datasets.format.bestScopeAll', { total: dataset.task_count })
  const run = runs?.find((r) => r.id === best.id)
  // Before the Run list arrives, the number of Runs on the same taskset is unknown.
  const peers = !runs
    ? '–'
    : run
      ? runs.filter((r) => tasksetKeyOf(r) === tasksetKeyOf(run)).length
      : 0
  const date = best.started_at ? ` · ${monthDay(best.started_at)}` : ''
  return {
    line: `${scope} · ${best.model}${date} · Runs ${peers}`,
    title: `${pct(best.score)} · ${best.task_set_name ? `taskset ${best.task_set_name} ${n}/${dataset.task_count} task` : i18n.t('datasets.format.bestTitleAll', { total: dataset.task_count })} · ${best.model}${date}`,
  }
}

/** Taskset picked by the Run; a deleted taskset keeps only its name. */
export function tasksetLabelOf(run: RunSummary) {
  if (run.task_set_id) return run.task_set_name ?? run.task_set_id.slice(0, 8)
  if (run.task_set_name)
    return i18n.t('datasets.format.deletedTaskset', { name: run.task_set_name })
  return run.task_count === null ? '(manual selection)' : `(manual selection · ${run.task_count})`
}

/** Note shown when deleting a taskset that has Runs. */
export const deleteTip = (set: TaskSetSummary) =>
  set.run_count > 0 ? i18n.t('datasets.format.deleteTip', { count: set.run_count }) : ''
