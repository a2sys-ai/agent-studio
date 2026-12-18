import { useMemo } from 'react'

import { useRuns, type RunSummary } from '@/api/queries/runs'

export type VariantRuns = {
  /**
   * Repeats in creation order; k in #k is the index +
   * 1 (`repeatNumberOf` in `experiments/stats.ts`).
   */
  repeats: RunSummary[]
  /** Fork runs branching from this Run's repeats; not counted in scores or totals. */
  forks: RunSummary[]
  isPending: boolean
  error: Error | null
}

/**
 * Gather one Run on screen (a run group on the server) from the history (`GET /api/runs`).
 * The experiment screen counts from the same list (`ExperimentPage`), so no extra request is made.
 */
export function useVariantRuns(variantId: string): VariantRuns {
  const { data, isPending, error } = useRuns()
  return useMemo(() => {
    const members = (data ?? []).filter((run) => run.variant_id === variantId)
    return {
      repeats: members
        .filter((run) => run.kind === 'benchmark')
        .sort((a, b) => a.created_at.localeCompare(b.created_at)),
      forks: members.filter((run) => run.kind === 'fork'),
      isPending,
      error,
    }
  }, [data, variantId, isPending, error])
}

/** Repeat number; 0 for runs that are not repeats. */
export function repeatIndexOf(repeats: RunSummary[], runId: string) {
  return repeats.findIndex((run) => run.id === runId) + 1
}
