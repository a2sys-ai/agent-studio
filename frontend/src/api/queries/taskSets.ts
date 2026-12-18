import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo } from 'react'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

/**
 * A named list of tasks picked from one Harbor dataset version.
 * Locking freezes its contents, after which runs can point to it.
 */
export type TaskSet = components['schemas']['TaskSetRead']
export type TaskSetSummary = components['schemas']['TaskSetSummary']
export type TaskSetCreate = components['schemas']['TaskSetCreate']
export type TaskSetUpdate = components['schemas']['TaskSetUpdate']

export const TASK_SETS_KEY = ['task-sets'] as const

/** Every saved set. The list carries sizes only; task names come with the detail. */
export function useTaskSets() {
  return useQuery({
    queryKey: TASK_SETS_KEY,
    queryFn: async (): Promise<TaskSetSummary[]> => {
      const { data } = await api.GET('/api/task-sets')
      return data ?? []
    },
  })
}

/**
 * Set names by id, for list filters, since runs only hold `task_set_id`.
 */
export function useTaskSetNames() {
  const { data } = useTaskSets()
  return useMemo(() => new Map((data ?? []).map((set) => [set.id, set.name])), [data])
}

/** One set. The experiment form calls this directly when a set is picked, to fill its fields. */
export async function fetchTaskSet(id: string): Promise<TaskSet> {
  const { data } = await api.GET('/api/task-sets/{id}', { params: { path: { id } } })
  // The onResponse middleware throws on errors, so the body is present here.
  return data as TaskSet
}

export function useTaskSet(id: string) {
  return useQuery({
    queryKey: [...TASK_SETS_KEY, id],
    enabled: id !== '',
    queryFn: () => fetchTaskSet(id),
  })
}

export function useCreateTaskSet() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (payload: TaskSetCreate): Promise<TaskSet> => {
      const { data } = await api.POST('/api/task-sets', { body: payload })
      // The onResponse middleware throws on errors, so the body is present here.
      return data as TaskSet
    },
    onSuccess: (created) => {
      queryClient.setQueryData([...TASK_SETS_KEY, created.id], created)
      void queryClient.invalidateQueries({ queryKey: TASK_SETS_KEY, exact: true })
    },
  })
}

export function useUpdateTaskSet(id: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (payload: TaskSetUpdate): Promise<TaskSet> => {
      const { data } = await api.PATCH('/api/task-sets/{id}', {
        params: { path: { id } },
        body: payload,
      })
      return data as TaskSet
    },
    onSuccess: (updated) => {
      queryClient.setQueryData([...TASK_SETS_KEY, id], updated)
      void queryClient.invalidateQueries({ queryKey: TASK_SETS_KEY, exact: true })
    },
  })
}

/** Edit from a list row; used by the visibility toggle and Archive. */
export function usePatchTaskSet() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: TaskSetUpdate }): Promise<TaskSet> => {
      const { data } = await api.PATCH('/api/task-sets/{id}', {
        params: { path: { id } },
        body,
      })
      return data as TaskSet
    },
    onSuccess: (updated) => {
      queryClient.setQueryData([...TASK_SETS_KEY, updated.id], updated)
      void queryClient.invalidateQueries({ queryKey: TASK_SETS_KEY, exact: true })
    },
  })
}

export function useDeleteTaskSet() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (id: string): Promise<void> => {
      await api.DELETE('/api/task-sets/{id}', { params: { path: { id } } })
    },
    onSuccess: (_result, id) => {
      queryClient.removeQueries({ queryKey: [...TASK_SETS_KEY, id] })
      void queryClient.invalidateQueries({ queryKey: TASK_SETS_KEY, exact: true })
    },
  })
}
