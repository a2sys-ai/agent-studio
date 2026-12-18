import { useQuery } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

export type TaskDefinition = components['schemas']['TaskDefinition']

/**
 * One problem definition, fetched apart from run outputs because it comes from another source.
 */
export function useTaskDefinition(dataset: string, version: string, task: string) {
  return useQuery({
    // An empty version is left for the server to judge; some runs never recorded one.
    enabled: Boolean(dataset && task),
    queryKey: ['tasks', dataset, version, task],
    queryFn: async (): Promise<TaskDefinition | null> => {
      const { data } = await api.GET('/api/tasks', {
        params: { query: { dataset, version, task } },
      })
      return data ?? null
    },
  })
}
