import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { AGENTS_KEY } from '@/api/queries/agents'
import { api } from '@/api/client'
import type { components } from '@/api/generated'
import { RUNS_KEY, type RunSummary } from '@/api/queries/runs'

/**
 * A benchmark experiment. Runs and comparison reports belong to it.
 * Agents are linked rather than owned, so several experiments can share one.
 */
export type Experiment = components['schemas']['ExperimentRead']
export type ExperimentCreate = components['schemas']['ExperimentCreate']
export type ExperimentUpdate = components['schemas']['ExperimentUpdate']

export const EXPERIMENTS_KEY = ['experiments'] as const

export function useExperiments() {
  return useQuery({
    queryKey: EXPERIMENTS_KEY,
    queryFn: async (): Promise<Experiment[]> => {
      const { data } = await api.GET('/api/experiments')
      return data ?? []
    },
  })
}

export function useExperiment(id: string) {
  return useQuery({
    queryKey: [...EXPERIMENTS_KEY, id],
    queryFn: async (): Promise<Experiment> => {
      const { data } = await api.GET('/api/experiments/{experiment_id}', {
        params: { path: { experiment_id: id } },
      })
      return data as Experiment
    },
  })
}

export function useCreateExperiment() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: ExperimentCreate): Promise<Experiment> => {
      const { data } = await api.POST('/api/experiments', { body: payload })
      return data as Experiment
    },
    onSuccess: (created) => {
      queryClient.setQueryData([...EXPERIMENTS_KEY, created.id], created)
      void queryClient.invalidateQueries({ queryKey: EXPERIMENTS_KEY, exact: true })
    },
  })
}

export function useUpdateExperiment(id: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: ExperimentUpdate): Promise<Experiment> => {
      const { data } = await api.PATCH('/api/experiments/{experiment_id}', {
        params: { path: { experiment_id: id } },
        body: payload,
      })
      return data as Experiment
    },
    onSuccess: (updated) => {
      queryClient.setQueryData([...EXPERIMENTS_KEY, id], updated)
      void queryClient.invalidateQueries({ queryKey: EXPERIMENTS_KEY, exact: true })
    },
  })
}

function useExperimentChange<T>(id: string, change: (value: T) => Promise<Experiment>) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: change,
    onSuccess: (updated) => {
      queryClient.setQueryData([...EXPERIMENTS_KEY, id], updated)
      void queryClient.invalidateQueries({ queryKey: EXPERIMENTS_KEY, exact: true })
    },
  })
}

export function useSetExperimentEditors(id: string) {
  return useExperimentChange(id, async (emails: string[]) => {
    const { data } = await api.PUT('/api/experiments/{experiment_id}/editors', {
      params: { path: { experiment_id: id } },
      body: { emails },
    })
    return data as Experiment
  })
}

/**
 * Candidates for Compare's Add group: repeats from other Experiments on the taskset of `sample`.
 * The server decides which Runs qualify.
 */
export function useCompareCandidates(experimentId: string, sample: RunSummary | null) {
  return useQuery({
    queryKey: [...EXPERIMENTS_KEY, experimentId, 'compare-candidates', sample?.id],
    enabled: sample !== null,
    queryFn: async (): Promise<RunSummary[]> => {
      if (sample === null) return []
      const query = sample.task_set_id
        ? { task_set_id: sample.task_set_id }
        : {
            benchmark: sample.benchmark,
            subset: sample.subset,
            ...(sample.task_digest ? { task_digest: sample.task_digest } : {}),
          }
      const { data } = await api.GET('/api/experiments/{experiment_id}/compare-candidates', {
        params: { path: { experiment_id: experimentId }, query },
      })
      return data ?? []
    },
  })
}

/**
 * Delete the experiment with its Runs, agent links and reports, and agents nothing else uses.
 * The server answers 409 while a run is unfinished.
 */
export function useDeleteExperiment() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (id: string): Promise<void> => {
      await api.DELETE('/api/experiments/{experiment_id}', {
        params: { path: { experiment_id: id } },
      })
    },
    onSuccess: (_result, id) => {
      queryClient.removeQueries({ queryKey: [...EXPERIMENTS_KEY, id] })
      void queryClient.invalidateQueries({ queryKey: EXPERIMENTS_KEY, exact: true })
      void queryClient.invalidateQueries({ queryKey: RUNS_KEY })
      void queryClient.invalidateQueries({ queryKey: AGENTS_KEY })
    },
  })
}
