import { useQuery } from '@tanstack/react-query'
import { useCallback } from 'react'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

/** The server computes aggregates, intervals and axis checks against every baseline group.
 * The screen picks one baseline and computes task cell deltas (`compareView`). */
export type CompareRequest = components['schemas']['CompareRequest']
export type ConditionAxis = NonNullable<components['schemas']['ConditionField']['axis']>
type CompareResponse = components['schemas']['CompareResult']
type GroupSummary = components['schemas']['GroupSummary']
type GroupStats = components['schemas']['GroupStats']
type MetricDelta = components['schemas']['MetricDelta']
type Contrast = components['schemas']['Contrast']

/** Axes that differ from the baseline group and axes that were not recorded. */
export type GroupCondition = { differs: ConditionAxis[]; unknown: ConditionAxis[] }

/** A group seen against the chosen baseline group. */
export type CompareGroup = Omit<GroupSummary, 'contrasts' | 'trial_metrics'> & {
  condition: GroupCondition | null
  success_delta: MetricDelta | null
  trial_metrics: (GroupSummary['trial_metrics'][number] & { delta: MetricDelta | null })[]
}
export type CompareTaskCell = components['schemas']['TaskCell'] & { success_delta: number | null }
type CompareTaskRow = Omit<CompareResponse['tasks'][number], 'cells'> & {
  cells: (CompareTaskCell | null)[]
}
export type CompareResult = Omit<CompareResponse, 'groups' | 'tasks'> & {
  groups: CompareGroup[]
  tasks: CompareTaskRow[]
}

/** The baseline is not in the key, so changing it reuses the response. null adds no deltas. */
export function useCompare(request: CompareRequest | null, baseline: number | null) {
  const select = useCallback(
    (response: CompareResponse | null) => response && compareView(response, baseline),
    [baseline],
  )
  return useQuery({
    // Group names are display only, so renaming does not recompute.
    queryKey: ['insights', 'compare', request && request.groups.map((group) => group.run_ids)],
    enabled: request !== null,
    // Recompute only on Refresh; refetching on focus would blank the results while GCS is read.
    staleTime: Infinity,
    queryFn: async (): Promise<CompareResponse | null> => {
      if (request === null) return null
      const { data } = await api.POST('/api/insights/compare', { body: request })
      return data ?? null
    },
    select,
  })
}

/** Recomputes only on Refresh, like `useCompare`. */
export function useCompareStats(groups: string[][]) {
  return useQuery({
    queryKey: ['insights', 'compare-stats', groups],
    enabled: groups.length > 0,
    staleTime: Infinity,
    queryFn: async (): Promise<GroupStats[] | null> => {
      // refetch ignores enabled, and the server rejects empty groups.
      if (groups.length === 0) return null
      const { data } = await api.POST('/api/insights/compare/stats', {
        body: { groups: groups.map((run_ids, index) => ({ name: `G${index}`, run_ids })) },
      })
      return data ?? null
    },
    select: statsView,
  })
}

function statsView(response: GroupStats[] | null): CompareGroup[] | null {
  if (response === null) return null
  return response.map((group) => ({
    ...group,
    condition: null,
    success_delta: null,
    trial_metrics: group.trial_metrics.map((item) => ({ ...item, delta: null })),
  }))
}

export function conditionOf(statuses: Contrast['axes']): GroupCondition {
  const axesWith = (status: string) =>
    Object.keys(statuses).filter((axis) => statuses[axis] === status) as ConditionAxis[]
  return { differs: axesWith('differs'), unknown: axesWith('unknown') }
}

export function compareView(response: CompareResponse, baseline: number | null): CompareResult {
  return {
    ...response,
    groups: response.groups.map(({ contrasts, ...group }) => {
      const contrast = baseline === null ? null : (contrasts[baseline] ?? null)
      return {
        ...group,
        condition: contrast && conditionOf(contrast.axes),
        success_delta: contrast?.success_delta ?? null,
        trial_metrics: group.trial_metrics.map((item) => ({
          ...item,
          delta: contrast?.trial_metrics[item.metric] ?? null,
        })),
      }
    }),
    tasks: response.tasks.map((row) => {
      const base = baseline === null ? null : row.cells[baseline]
      return {
        ...row,
        cells: row.cells.map(
          (cell, index) =>
            cell && {
              ...cell,
              // A cell with no attempts (all trials ungraded) has no rate; 0 would invent a delta.
              success_delta:
                index === baseline || !base || !cell.planned || !base.planned
                  ? null
                  : cell.success_rate - base.success_rate,
            },
        ),
      }
    }),
  }
}

/**
 * Run conditions per column of the Conditions tab, checked against the baseline column. It reads no
 * results, so unchecked Runs can be columns too. `groups` holds each column's Run ids.
 */
export function useCompareConditions(groups: string[][], baseline: number | null) {
  return useQuery({
    queryKey: ['insights', 'compare-conditions', groups, baseline],
    enabled: groups.length > 0,
    queryFn: async () => {
      const { data } = await api.POST('/api/insights/compare/conditions', {
        body: { groups, baseline },
      })
      return data ?? null
    },
  })
}
