import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

/**
 * Choices for the experiment form, proxied by the server from their sources:
 * models from the provider API, datasets from the Harbor registry.
 */
export type LlmModel = components['schemas']['ModelRead']
export type RuntimeModel = components['schemas']['RuntimeModel']
export type Dataset = components['schemas']['DatasetRead']
export type DatasetTask = components['schemas']['DatasetTask']
export type DatasetStats = components['schemas']['DatasetStats']
export type TaskStats = components['schemas']['TaskStats']
export type TrialRef = components['schemas']['TrialRef']
export type BestRun = components['schemas']['BestRun']
export type DatasetTaskSummary = components['schemas']['DatasetTaskSummary']
export type SolveStat = components['schemas']['SolveStat']

const DATASETS_KEY = ['datasets'] as const

/** Models available for this provider; empty for providers without an adapter. */
export function useModels(provider: string) {
  return useQuery({
    queryKey: ['models', provider],
    enabled: provider !== '',
    queryFn: async (): Promise<LlmModel[]> => {
      const { data } = await api.GET('/api/models', { params: { query: { provider } } })
      return data ?? []
    },
  })
}

/** Gateway models called with the studio key, used by the workflow Inspection model field. */
export function useStudioModels() {
  return useQuery({
    queryKey: ['studio-models'],
    queryFn: async (): Promise<LlmModel[]> => {
      const { data } = await api.GET('/api/studio-models')
      return data ?? []
    },
  })
}

/**
 * Model choices and supported effort levels for fields that run on Claude or Codex credentials.
 */
export function useRuntimeModels() {
  return useQuery({
    queryKey: ['runtime-models'],
    queryFn: async (): Promise<RuntimeModel[]> => {
      const { data } = await api.GET('/api/runtime-models')
      return data ?? []
    },
  })
}

/** Published (name, version) pairs. */
export function useDatasets() {
  return useQuery({
    queryKey: DATASETS_KEY,
    queryFn: async (): Promise<Dataset[]> => {
      const { data } = await api.GET('/api/datasets')
      return data ?? []
    },
  })
}

/** The whole registry for admins, including private and non-runnable entries. */
export function useAllDatasets(enabled: boolean) {
  return useQuery({
    queryKey: [...DATASETS_KEY, { all: true }],
    enabled,
    queryFn: async (): Promise<Dataset[]> => {
      const { data } = await api.GET('/api/datasets', { params: { query: { all: true } } })
      return data ?? []
    },
  })
}

const tasksQuery = (name: string, version: string) => ({
  queryKey: [...DATASETS_KEY, name, version, 'tasks'],
  queryFn: async (): Promise<DatasetTask[]> => {
    const { data } = await api.GET('/api/datasets/{name}/{version}/tasks', {
      params: { path: { name, version } },
    })
    return data ?? []
  },
})

/** Task list query for one version, for screens that need it right away through fetchQuery. */
export function datasetTasksQuery(name: string, version: string) {
  return tasksQuery(name, version)
}

/** Tasks and task.toml declarations of a version, fetched apart since some have hundreds. */
export function useDatasetTasks(name: string, version: string) {
  return useQuery({ ...tasksQuery(name, version), enabled: name !== '' })
}

/** Per-task stats and About summary from runs on this version. */
export function useDatasetStats(name: string, version: string) {
  return useQuery({
    queryKey: [...DATASETS_KEY, name, version, 'stats'],
    enabled: name !== '',
    queryFn: async (): Promise<DatasetStats | null> => {
      const { data } = await api.GET('/api/datasets/{name}/{version}/stats', {
        params: { path: { name, version } },
      })
      return data ?? null
    },
  })
}

/** Best result of every version in one request, so list cards do not query each version. */
export function useDatasetBests() {
  return useQuery({
    queryKey: [...DATASETS_KEY, 'best'],
    queryFn: async (): Promise<Map<string, BestRun>> => {
      const { data } = await api.GET('/api/datasets/best')
      return new Map((data ?? []).map((item) => [`${item.name}\n${item.version}`, item.best]))
    },
  })
}

/** Difficulty and category counts of every published version in one request. */
export function useDatasetTaskSummaries() {
  return useQuery({
    queryKey: [...DATASETS_KEY, 'task-summaries'],
    queryFn: async (): Promise<Map<string, DatasetTaskSummary>> => {
      const { data } = await api.GET('/api/datasets/task-summaries')
      return new Map((data ?? []).map((item) => [`${item.name}\n${item.version}`, item]))
    },
  })
}

/** Update the description, recommended use and notes; the list carries them, so it refetches. */
export function useUpdateDatasetProfile(name: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: components['schemas']['DatasetProfileUpdate']) => {
      await api.PATCH('/api/datasets/{name}/profile', { params: { path: { name } }, body })
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: DATASETS_KEY }),
  })
}

export function useSetDatasetPublished() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (target: { name: string; version: string; published: boolean }) => {
      await api.PUT('/api/datasets/{name}/{version}/publication', {
        params: { path: { name: target.name, version: target.version } },
        body: { published: target.published },
      })
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: DATASETS_KEY }),
  })
}

export function usePinDatasetVersion(name: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (version: string) => {
      await api.PUT('/api/datasets/{name}/pinned-version', {
        params: { path: { name } },
        body: { version },
      })
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: DATASETS_KEY }),
  })
}

/** Have the server reload the source list; later list requests see the result. */
export function useRefreshDatasets() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      await api.POST('/api/datasets/refresh')
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: DATASETS_KEY }),
  })
}
