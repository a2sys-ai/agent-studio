import { useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'

import { api } from '@/api/client'
import { isUnfinished, RUNS_KEY, type RunSummary, useRuns } from '@/api/queries/runs'

/** How often the Experiment screen rereads its unfinished runs. */
export const EXPERIMENT_RUNS_POLL_MS = 30_000

/**
 * Keep run status current while this experiment has an unfinished run.
 * Each poll rereads only the unfinished runs and replaces those rows in the cached run list.
 * A run that left the answer has finished, so the whole list is reread once for its final values.
 * Polling stops once every run has finished, and skips a hidden tab.
 */
export function useRunsPolling(experimentId: string) {
  const queryClient = useQueryClient()
  const { data: runs } = useRuns()
  const live = (runs ?? []).some((run) => run.experiment_id === experimentId && isUnfinished(run))

  useEffect(() => {
    if (!live) return
    // A list read already under way is left to finish, or a slow one would never land.
    const rereadList = () =>
      queryClient.invalidateQueries({ queryKey: RUNS_KEY, exact: true }, { cancelRefetch: false })
    // An answer that arrives after the screen moved on is dropped.
    let active = true
    const timer = setInterval(() => {
      if (document.hidden) return
      // A failed poll falls back to the list, whose error the screen already shows.
      void refreshUnfinished().catch(() => {
        if (active) void rereadList()
      })
    }, EXPERIMENT_RUNS_POLL_MS)
    return () => {
      active = false
      clearInterval(timer)
    }

    async function refreshUnfinished() {
      const { data } = await api.GET('/api/runs/unfinished', {
        params: { query: { experiment_id: experimentId } },
      })
      if (!active || !data) return
      // Writing rows would clear a failed or outdated list, so that list is reread instead.
      const list = queryClient.getQueryState(RUNS_KEY)
      if (list?.error || list?.isInvalidated) return void rereadList()
      const fresh = new Map(data.map((run) => [run.id, run]))
      const cached = queryClient.getQueryData<RunSummary[]>(RUNS_KEY) ?? []
      const waiting = cached.filter(
        (run) => run.experiment_id === experimentId && isUnfinished(run),
      )
      const known = new Set(cached.map((run) => run.id))
      queryClient.setQueryData<RunSummary[]>(
        RUNS_KEY,
        // A row that finished while this request was out keeps its final status.
        (list) => list?.map((run) => (isUnfinished(run) && fresh.get(run.id)) || run),
        // Only some rows are fresh, so the list keeps the time it was last read in full.
        { updatedAt: list?.dataUpdatedAt },
      )
      // A finished run is no longer in the answer, and a run started elsewhere is not in the list.
      const changed =
        waiting.some((run) => !fresh.has(run.id)) || data.some((run) => !known.has(run.id))
      if (changed) void rereadList()
    }
  }, [live, experimentId, queryClient])
}
