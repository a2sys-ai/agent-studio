import type { CompareReport } from '@/api/queries/compareReports'
import type { CompareRequest } from '@/api/queries/insights'
import type { RunSummary } from '@/api/queries/runs'
import i18n from '@/i18n'
import { isCounted, isFailed, variantLabelOf, type Variant } from '@/routes/experiments/stats'

/** Same as the server's group limit, `MAX_GROUPS` in `models/compare.py`. */
export const MAX_COMPARED = 6

/**
 * Compare setup of one taskset. A Run on screen is a `variant_id` group, and one compare request
 * group holds that Run's finished repeats.
 */
export type CompareSetup = {
  /** null until the user picks, which means the latest six Runs. */
  checked: string[] | null
  /** Runs of other Experiments brought in through Add group */
  imported: string[]
  /** undefined means the top Run; null means no Baseline. */
  baseline?: string | null
  /** Repeat ids left out through Edit runs, per Run */
  excluded: Record<string, string[]>
  names: Record<string, string>
  /** Groups of the opened report whose Runs were deleted */
  deleted: { id: string; name: string }[]
  taskFilter: TaskFilter
}

export type TaskFilter = CompareReport['task_filter']

export const EMPTY_SETUP: CompareSetup = {
  checked: null,
  imported: [],
  excluded: {},
  names: {},
  deleted: [],
  taskFilter: 'runs',
}

/**
 * A Run whose repeats all failed or stopped has nothing to compare. A repeat failed only by an
 * ungraded trial still counts (`isCounted`).
 */
export function isComparable(variant: Variant) {
  return variant.repeats.some((run) => !isFailed(run) || isCounted(run))
}

/** Repeats that count and were not left out through Edit runs. */
export function countedOf(setup: CompareSetup, variant: Variant) {
  const excluded = setup.excluded[variant.id] ?? []
  return variant.repeats.filter((run) => isCounted(run) && !excluded.includes(run.id))
}

/** Finished repeats that cannot be compared: the Job failed, left no output or was stopped. */
export function droppedOf(variant: Variant) {
  return variant.repeats.filter((run) => isFailed(run) && !isCounted(run))
}

export function groupNameOf(setup: CompareSetup, variant: Variant) {
  return setup.names[variant.id] || variantLabelOf(variant.repeats[0])
}

export type CompareOrder = {
  /** Baseline first, then this Experiment's Runs newest first, then imported Runs. */
  ids: string[]
  checked: string[]
  base: Variant | null
  baseDeleted: boolean
  /** Runs of this Experiment hidden because every repeat failed or stopped */
  hidden: number
  variants: Map<string, Variant>
}

/**
 * Summary rows and checks. `own` holds this Experiment's Runs newest first, `others` the imported
 * ones. Checks always include the Baseline and never exceed `MAX_COMPARED`.
 */
export function orderOf(setup: CompareSetup, own: Variant[], others: Variant[]): CompareOrder {
  const shown = own.filter(isComparable)
  const variants = new Map([...shown, ...others].map((variant) => [variant.id, variant]))
  const idsAll = [...new Set([...shown.map((v) => v.id), ...setup.imported])].filter((id) =>
    variants.has(id),
  )
  const live = idsAll.filter((id) => countedOf(setup, variants.get(id)!).length > 0)
  const baseDeleted =
    typeof setup.baseline === 'string' && setup.deleted.some((group) => group.id === setup.baseline)
  const baseId =
    setup.baseline === null || baseDeleted
      ? null
      : (live.find((id) => id === setup.baseline) ?? live[0] ?? null)
  const ids = baseId ? [baseId, ...idsAll.filter((id) => id !== baseId)] : idsAll
  const chosen = (
    setup.checked ??
    shown
      .filter((variant) => countedOf(setup, variant).length > 0)
      .slice(0, MAX_COMPARED)
      .map((v) => v.id)
  ).filter((id) => live.includes(id))
  const checked =
    baseId && !chosen.includes(baseId)
      ? [baseId, ...chosen].slice(0, MAX_COMPARED)
      : chosen.slice(0, MAX_COMPARED)
  return {
    ids,
    checked,
    base: baseId ? variants.get(baseId)! : null,
    baseDeleted,
    hidden: own.length - shown.length,
    variants,
  }
}

/** The Baseline stays checked, and nothing more is checked once full. */
export function toggled(order: CompareOrder, id: string) {
  if (order.base?.id === id) return order.checked
  if (order.checked.includes(id)) return order.checked.filter((x) => x !== id)
  return order.checked.length < MAX_COMPARED ? [...order.checked, id] : order.checked
}

/** Label and disabled state of a row checkbox. */
export function checkStateOf(setup: CompareSetup, order: CompareOrder, id: string) {
  const full = !order.checked.includes(id) && order.checked.length >= MAX_COMPARED
  const disabled = countedOf(setup, order.variants.get(id)!).length === 0 || full
  const label =
    order.base?.id === id
      ? i18n.t('experiments.compareSelection.baselineAlways')
      : full
        ? i18n.t('experiments.compareSelection.full', { count: MAX_COMPARED })
        : i18n.t('experiments.compareSelection.add')
  return { label, disabled }
}

/** Compared Runs in Summary row order, Baseline first. */
export function comparedOf(order: CompareOrder) {
  return order.ids.filter((id) => order.checked.includes(id)).map((id) => order.variants.get(id)!)
}

/** The server needs two or more groups. `baseline` is null without a Baseline. */
export function requestOf(
  setup: CompareSetup,
  order: CompareOrder,
): { request: CompareRequest | null; baseline: number | null } {
  const compared = comparedOf(order)
  const groups = compared.map((variant) => ({
    name: groupNameOf(setup, variant),
    run_ids: countedOf(setup, variant).map((run) => run.id),
  }))
  const baseline = order.base ? 0 : null
  return { request: groups.length >= 2 ? { groups } : null, baseline }
}

/**
 * Sorted by Run id so changing checks, Baseline or row order keeps the same query.
 * `ids[i]` is the Run of `groups[i]`.
 */
export function statsGroupsOf(setup: CompareSetup, order: CompareOrder) {
  const ids = order.ids.filter((id) => countedOf(setup, order.variants.get(id)!).length > 0).sort()
  return {
    ids,
    groups: ids.map((id) => countedOf(setup, order.variants.get(id)!).map((run) => run.id)),
  }
}

/** The setup saved as a report. */
export function reportLayoutOf(setup: CompareSetup, order: CompareOrder) {
  const { request, baseline } = requestOf(setup, order)
  return { groups: request?.groups ?? [], base_group: baseline, task_filter: setup.taskFilter }
}

/**
 * Restore a saved report as a setup, one Run per group. A group without Runs stays as a deleted
 * row, and finished repeats missing from a group count as left out through Edit runs.
 */
export function setupOfReport(
  report: CompareReport,
  runs: Map<string, RunSummary>,
  variants: Map<string, Variant>,
  experimentId: string,
): CompareSetup {
  const setup: CompareSetup = { ...EMPTY_SETUP, checked: [], imported: [], excluded: {}, names: {} }
  const deleted: CompareSetup['deleted'] = []
  report.groups.forEach((group, index) => {
    const run = group.run_ids.map((id) => runs.get(id)).find(Boolean)
    const variant = run && variants.get(run.variant_id)
    if (!variant) {
      const id = `deleted:${index}`
      deleted.push({ id, name: group.name })
      if (report.base_group === index) setup.baseline = id
      return
    }
    setup.checked!.push(variant.id)
    if (run.experiment_id !== experimentId) setup.imported.push(variant.id)
    if (report.base_group === index) setup.baseline = variant.id
    if (group.name !== variantLabelOf(variant.repeats[0])) setup.names[variant.id] = group.name
    const left = variant.repeats.filter(
      (repeat) => isCounted(repeat) && !group.run_ids.includes(repeat.id),
    )
    if (left.length) setup.excluded[variant.id] = left.map((repeat) => repeat.id)
  })
  if (report.base_group === null) setup.baseline = null
  return { ...setup, deleted, taskFilter: report.task_filter }
}

/** A Run that points at the report's taskset; null when every group's Runs were deleted. */
export function reportSampleOf(report: CompareReport, runs: Map<string, RunSummary>) {
  for (const group of report.groups)
    for (const id of group.run_ids) if (runs.has(id)) return runs.get(id)!
  return null
}
