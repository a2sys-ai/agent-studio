import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

/**
 * A saved Compare setup and its notes, without computed results: opening it calls the compare API
 * with `groups` again. It appears only in the Saved reports of the Experiment it was saved in.
 */
export type CompareReport = components['schemas']['CompareReportRead']
export type CompareReportCreate = components['schemas']['CompareReportCreate']
export type CompareReportUpdate = components['schemas']['CompareReportUpdate']
export type PrimaryMetric = CompareReport['primary_metric']

const COMPARE_REPORTS_KEY = ['compare-reports'] as const

/** Reports saved in that Experiment, most recently updated first. */
export function useCompareReports(experimentId: string) {
  return useQuery({
    queryKey: [...COMPARE_REPORTS_KEY, experimentId],
    queryFn: async (): Promise<CompareReport[]> => {
      const { data } = await api.GET('/api/insights/compare-reports', {
        params: { query: { experiment_id: experimentId } },
      })
      return data ?? []
    },
  })
}

export function useCreateCompareReport() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (payload: CompareReportCreate): Promise<CompareReport> => {
      const { data } = await api.POST('/api/insights/compare-reports', { body: payload })
      return data as CompareReport
    },
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: COMPARE_REPORTS_KEY }),
  })
}

export function useUpdateCompareReport() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({
      id,
      ...payload
    }: CompareReportUpdate & { id: string }): Promise<CompareReport> => {
      const { data } = await api.PATCH('/api/insights/compare-reports/{id}', {
        params: { path: { id } },
        body: payload,
      })
      return data as CompareReport
    },
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: COMPARE_REPORTS_KEY }),
  })
}

export function useDeleteCompareReport() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (id: string): Promise<void> => {
      await api.DELETE('/api/insights/compare-reports/{id}', { params: { path: { id } } })
    },
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: COMPARE_REPORTS_KEY }),
  })
}
