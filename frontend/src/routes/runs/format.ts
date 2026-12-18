import type { LlmModel } from '@/api/queries/catalog'
import type { RunSummary, ScoreConfig } from '@/api/queries/runs'
import {
  formatScore,
  isAccuracy,
  SCORE_PILL,
  scoreToneOf,
  type ScoreTone,
} from '@/routes/runs/scoring'
import i18n from '@/i18n'
import { asUtcDate } from '@/lib/date'

/** Formatting rules so the list and detail call the same run by the same words. */

/** Trailing hash of run_id, the short name for a run on screen. */
export function shortId(run: RunSummary) {
  return run.run_id.split('__').at(-1) ?? run.run_id
}

export function datasetOf(run: RunSummary) {
  return `${run.benchmark}:${run.subset}`
}

/**
 * Task sets the runs point to, as filter options; only runs with a locked set have one.
 * Names fall back to the id prefix, so a failed set list leaves no blank label.
 */
export function taskSetOptionsOf(runs: RunSummary[], names: Map<string, string>) {
  const ids = new Set(runs.map((run) => run.task_set_id).filter((id): id is string => id !== null))
  return [...ids]
    .map((id) => ({ value: id, label: names.get(id) ?? id.slice(0, 8) }))
    .sort((a, b) => a.label.localeCompare(b.label))
}

/** MAX_TAGS and MAX_TAG_LENGTH in models/run.py; the server rejects more with 422. */
export const MAX_TAGS = 10
export const MAX_TAG_LENGTH = 40

/** MAX_ATTEMPTS in services/leases.py: how many times one request can be picked up. */
export const MAX_ATTEMPTS = 3

// Characters Python's `str.split()` treats as whitespace. Unlike
// JS `\s`, U+FEFF is out and U+001C–U+001F and U+0085 are in.
const PYTHON_WHITESPACE =
  // eslint-disable-next-line no-control-regex -- Python treats U+001C–U+001F as whitespace too.
  /[\t\n\v\f\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/

/**
 * Same rule as normalize_tags in models/run.py, so the screen shows tags as they will be stored.
 */
export function normalizeTag(value: string): string {
  return value.toLowerCase().split(PYTHON_WHITESPACE).filter(Boolean).join('-')
}

/** Whether a tag exceeds the server limit, counted in code points like the server's `len`. */
export function tagTooLong(raw: string): boolean {
  return [...normalizeTag(raw)].length > MAX_TAG_LENGTH
}

/** Tags used in these runs with their counts, most used first. */
export function tagCountsOf(runs: Pick<RunSummary, 'tags'>[]) {
  const counts = new Map<string, number>()
  for (const run of runs) {
    for (const tag of run.tags) counts.set(tag, (counts.get(tag) ?? 0) + 1)
  }
  return [...counts]
    .map(([tag, count]) => ({ tag, count }))
    .sort((a, b) => b.count - a.count || a.tag.localeCompare(b.tag))
}

/**
 * Agent name shown on screen: the registered Agent's
 * name if it points to one, else the manifest's string.
 */
export function agentNameOf(run: RunSummary) {
  return run.agent_name ?? run.agent
}

/**
 * One-line identity of a run, same rule as the Agent's `identityOf`.
 * `agent_ref` may be a branch, a version number or empty, so empty parts are skipped.
 */
export function agentRefOf(run: RunSummary) {
  return run.agent_ref ? `${agentNameOf(run)} @ ${run.agent_ref}` : agentNameOf(run)
}

/**
 * Score denominator: tasks meant to run, so 3 scored of 6 does not read as 100%.
 * Falls back to the scored count when `task_count` is unknown or smaller.
 */
export function taskTotalOf(run: RunSummary) {
  return Math.max(run.task_count ?? 0, run.done)
}

/**
 * Run options as text: `reasoning_effort=low, max_turns=40` for runtime options, and
 * `run · max_steps=50 / retrieval · top_k=8` for nested SDK agent options.
 */
export function agentOptionsText(options: Record<string, unknown>) {
  const flat = (values: Record<string, unknown>) =>
    Object.entries(values)
      .map(([name, value]) => `${name}=${value}`)
      .join(', ')
  const nested = Object.values(options).some((value) => typeof value === 'object')
  if (!nested) return flat(options)
  const run = (options.run ?? {}) as Record<string, unknown>
  const extensions = (options.extensions ?? {}) as Record<string, Record<string, unknown>>
  return [
    ...(Object.keys(run).length ? [`run · ${flat(run)}`] : []),
    ...Object.entries(extensions).map(([id, values]) => `${id} · ${flat(values)}`),
  ].join(' / ')
}

/**
 * Names to enable per Harness kind (RunSelection in `models/run.py`).
 * Kinds without a key are all enabled and left out; an empty array shows `none`.
 */
export function harnessSelectionParts(selection: Record<string, string[] | null | undefined>) {
  return Object.entries(selection)
    .filter((entry): entry is [string, string[]] => Array.isArray(entry[1]))
    .map(([kind, names]) => `${kind}: ${names.length ? names.join(', ') : 'none'}`)
}

/**
 * Score numerator: reward sum for mean-scored runs (`mean_scored`), pass count otherwise.
 * The sum is final only when the run ends, so running runs fall back to the pass count.
 */
export function scorePointsOf(run: RunSummary) {
  return run.reward_sum ?? run.resolved
}

/** Numerator shown next to the score; reward sums of mean-scored runs show two decimals. */
export function scorePointsTextOf(run: RunSummary) {
  return run.reward_sum == null ? String(run.resolved) : run.reward_sum.toFixed(2)
}

/**
 * What the numerator counts: resolved for pass counts, reward sum for mean rewards.
 * Decided like `scorePointsTextOf`, by whether `reward_sum` exists.
 */
export function scoreUnitOf(run: RunSummary) {
  return run.reward_sum == null ? 'resolved' : i18n.t('runs.format.rewardSum')
}

export type GradedTone = ScoreTone

/**
 * Result text and color of a scored trial: pass or fail for pass-rate runs, otherwise the
 * reward in the dataset's unit with a three-band color.
 */
export function gradedOf(
  reward: number,
  resolved: boolean,
  scoring: ScoreConfig,
): { status: string; tone: GradedTone } {
  if (isAccuracy(scoring))
    return { status: resolved ? 'resolved' : 'failed', tone: resolved ? 'good' : 'crit' }
  return { status: `reward ${formatScore(scoring, reward)}`, tone: scoreToneOf(scoring, reward) }
}

/** Classes that color a pill with the `gradedOf` tone. */
export const GRADED_PILL_TONES: Record<GradedTone, string> = SCORE_PILL

/** Score for sorting and ranking; scoreOf is for display. */
export function scoreRatioOf(run: RunSummary) {
  const total = taskTotalOf(run)
  return total === 0 ? 0 : scorePointsOf(run) / total
}

export function scoreOf(run: RunSummary) {
  return run.done === 0 ? '—' : `${(scoreRatioOf(run) * 100).toFixed(1)}%`
}

/** Keeps the value's digits; the twelve-digit cap only trims floating-point tails from sums. */
const cost = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 12,
  useGrouping: false,
})

/**
 * Cost text; cutting at cents would show runs costing
 * a few tenths of a cent as $0.00, like free ones.
 */
export function costOf(value: number) {
  return `$${cost.format(value)}`
}

/**
 * Shows input and output prices apart, since one combined value would hide which is which.
 *
 * A negative price means no price. OpenRouter gives auto models, whose price depends on the model it picks, a price of -1.
 */
export function priceOf(model: LlmModel) {
  const { prompt_usd_per_million: input, completion_usd_per_million: output } = model
  if (input === null || output === null || input < 0 || output < 0) return '–'
  return `${costOf(input)} / ${costOf(output)} /1M`
}

/**
 * Share read from cache; the denominator is input tokens, which include the cached ones.
 * No rate when either is missing, since 0 would make unreported runs look like runs without cache.
 */
export function hitRate(cached: number | null | undefined, input: number | null | undefined) {
  if (cached === null || cached === undefined || !input) return null
  return cached / input
}

export function percent(ratio: number | null) {
  return ratio === null ? '—' : `${(ratio * 100).toFixed(1)}%`
}

/**
 * Combines the four token kinds into one in/out/rea/cache cell; a single — when all are missing.
 */
export function tokensOf(run: RunSummary) {
  const parts = [run.tokens_input, run.tokens_output, run.tokens_reasoning, run.tokens_cached]
  if (parts.every((value) => value === null)) return '—'
  return parts.map((value) => (value === null ? '—' : compact(value))).join('/')
}

/**
 * Shorten token counts to 1.23M, 12K or 1.2K, and leave them as is below 1K.
 * Only for aggregated tokens; a single trace call keeps the full number.
 */
export function compact(value: number) {
  const size = Math.abs(value)
  // Values that would round to 1000K, like 999,600, become M;
  // values that would be 10.0K, like 9,960, become integer K.
  if (size >= 999_500) return `${(value / 1_000_000).toFixed(2)}M`
  if (size >= 9_950) return `${Math.round(value / 1_000)}K`
  if (size >= 1_000) return `${(value / 1_000).toFixed(1)}K`
  return String(value)
}

/** Runs submitted but not started have no start time. */
export function startedAt(run: RunSummary) {
  return run.started_at === null ? null : asUtcDate(run.started_at)
}

/** Running runs have no end time. */
export function finishedAt(run: RunSummary) {
  return run.finished_at === null ? null : asUtcDate(run.finished_at)
}

/**
 * Time during which serving matching may not have run yet: the server matches every 60 seconds
 * (`JOIN_SECONDS`) once `SETTLE` (10 minutes) has passed after a run ends (`services/serving.py`).
 */
export const SERVING_JOIN_DELAY_MS = 11 * 60_000

/**
 * Whether serving values may not be attached yet: running,
 * or finished less than `SERVING_JOIN_DELAY_MS` ago.
 */
export function servingPendingOf(run: RunSummary, live: boolean, now: number) {
  const done = finishedAt(run)
  return live || (done !== null && now - done.getTime() < SERVING_JOIN_DELAY_MS)
}

/** Run date cell; empty until the run starts. */
export function startedStamp(run: RunSummary) {
  const started = startedAt(run)
  return started === null ? '—' : shortStamp(started)
}

export function durationMinutes(run: RunSummary) {
  const started = startedAt(run)
  const finished = finishedAt(run)
  if (started === null || finished === null) return null
  return Math.round((finished.getTime() - started.getTime()) / 60_000)
}

/**
 * Minutes taken: start to end when finished, start to now while running, 0 before it starts.
 */
export function durationMinutesAt(run: RunSummary, now: number) {
  const started = startedAt(run)
  if (started === null) return 0
  const finished = finishedAt(run)
  return Math.max(0, Math.round(((finished?.getTime() ?? now) - started.getTime()) / 60_000))
}

/**
 * Elapsed time of a running run, measured to now.
 * Seconds are shown so the ticking value tells a live screen from a frozen one.
 */
export function elapsedOf(run: RunSummary, now: number) {
  const started = startedAt(run)
  if (started === null) return '—'
  const seconds = Math.max(0, Math.round((now - started.getTime()) / 1000))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ${String(seconds % 60).padStart(2, '0')}s`
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, '0')}m`
}

export function durationOf(run: RunSummary) {
  const minutes = durationMinutes(run)
  if (minutes === null) return '—'
  if (minutes < 60) return `${minutes}m`
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, '0')}m`
}

/** MM/DD HH:MM in the browser time zone; the full stamp with the year stays in title. */
export function shortStamp(date: Date) {
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** Output tasks are `suite/problem`; the screen shows the two apart. */
export function taskName(task: string) {
  return task.split('/').at(-1) ?? task
}

export function taskSuite(task: string) {
  return task.split('/').slice(0, -1).join('/')
}

export function stageTimeOf({
  startedAt,
  finishedAt,
  running,
  now,
}: {
  startedAt: string | null | undefined
  finishedAt: string | null | undefined
  running: boolean
  now: number
}) {
  if (!startedAt) return i18n.t('runs.format.noRecord')
  if (!finishedAt && !running) return i18n.t('runs.format.noEndTime')
  const seconds = Math.max(
    0,
    Math.round(((finishedAt ? Date.parse(finishedAt) : now) - Date.parse(startedAt)) / 1000),
  )
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ${String(seconds % 60).padStart(2, '0')}s`
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, '0')}m`
}
