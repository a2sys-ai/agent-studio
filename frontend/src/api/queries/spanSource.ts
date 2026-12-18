import { useQuery } from '@tanstack/react-query'

import { api } from '@/api/client'
import { RUNS_KEY, type SpanNode } from '@/api/queries/runs'

/**
 * Source the Trace explorer uses to fetch the full body of a truncated span.
 * Benchmarks address it by run and trial, workflows by run alone.
 */
export type SpanSource = {
  key: readonly unknown[]
  fetchSpan: (spanId: string) => Promise<SpanNode | null>
}

export function useSpanBody(source: SpanSource, spanId: string, enabled: boolean) {
  return useQuery({
    enabled: enabled && spanId !== '',
    queryKey: [...source.key, 'span', spanId],
    queryFn: () => source.fetchSpan(spanId),
  })
}

export function benchmarkSpanSource(runId: string, trial: string): SpanSource {
  return {
    key: [...RUNS_KEY, runId, 'trace', trial],
    fetchSpan: async (spanId) => {
      const { data } = await api.GET('/api/runs/{id}/trace/span', {
        params: { path: { id: runId }, query: { trial, span_id: spanId } },
      })
      return data ?? null
    },
  }
}
