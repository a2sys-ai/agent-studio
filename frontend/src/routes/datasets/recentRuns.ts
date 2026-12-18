import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'

import { api } from '@/api/client'
import type { components } from '@/api/generated'
import { RUNS_KEY, type ProblemResult } from '@/api/queries/runs'
import { problemPath, repeatPath } from '@/routes/runs/paths'

export type TaskRun = components['schemas']['TaskRun']
export type RecentFilter = 'all' | 'resolved' | 'failed'

/** Latest five runs on this version that include this task; the server filters by result. */
export function useTaskRuns(name: string, version: string, task: string, result: RecentFilter) {
  return useQuery({
    queryKey: ['datasets', name, version, 'task-runs', task, result],
    queryFn: async (): Promise<TaskRun[]> => {
      const { data } = await api.GET('/api/datasets/{name}/{version}/task-runs', {
        params: { path: { name, version }, query: { task, result } },
      })
      return data ?? []
    },
  })
}

type TrialTarget = {
  id: string
  experiment_id: string
  variant_id: string
  trial_name: string | null
}

/**
 * Open a trial's Problem detail, looking up the output-side task name in the run results.
 * When it is not found or there is no trial yet, open the repeat instead.
 */
export function useOpenTrial() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  return async (target: TrialTarget) => {
    const fallback = repeatPath(target.experiment_id, target.variant_id, target.id)
    if (!target.trial_name) return void navigate(fallback)
    try {
      const results = await queryClient.fetchQuery({
        queryKey: [...RUNS_KEY, target.id, 'results'],
        queryFn: async (): Promise<ProblemResult[]> => {
          const { data } = await api.GET('/api/runs/{id}/results', {
            params: { path: { id: target.id } },
          })
          return data ?? []
        },
      })
      const found = results.find((r) => r.trial_name === target.trial_name)
      void navigate(found ? problemPath(target, found.task) : fallback)
    } catch {
      void navigate(fallback)
    }
  }
}
