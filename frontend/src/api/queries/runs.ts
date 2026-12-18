import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { AGENTS_KEY } from '@/api/queries/agents'
import { ApiError, api } from '@/api/client'
import type { components } from '@/api/generated'

export type RunSummary = components['schemas']['RunSummary']
/** One run in detail; unlike the list, it carries `task_names`. */
export type RunDetail = components['schemas']['RunDetail']
/** Scoring settings of a dataset, in the same shape on run and dataset responses. */
export type ScoreConfig = components['schemas']['ScoreConfig']
export type ProblemResult = components['schemas']['ProblemResult']
/** Share of the model that actually served the calls; `model` is null when that is unknown. */
export type ModelUsage = components['schemas']['ModelUsage']
/** Consecutive calls in one trial served by the same model, in call order. */
export type ModelSegment = components['schemas']['ModelSegment']
export type ProblemDetail = components['schemas']['ProblemDetail']
export type TrialTest = components['schemas']['TrialTest']
export type AnalysisCause = components['schemas']['AnalysisCause']
/** Submission that creates several Runs with the same settings. */
export type RunBatchStart = components['schemas']['RunBatchStart']
/** Response of a batch submission: the Runs created and where it stopped. */
export type RunBatchResult = components['schemas']['RunBatchResult']
export type RunSelection = components['schemas']['RunSelection']
/** Progress a run publishes while running; it stays readable after the run ends. */
export type RunProgress = components['schemas']['RunProgress']
export type TrialProgress = components['schemas']['TrialProgress']
/** One entry of a trial's output files, named as the storage listing returns it. */
export type TrialFile = components['schemas']['TrialFile']
export type SpanTrace = components['schemas']['SpanTrace']
export type SpanNode = components['schemas']['SpanNode']
export type TrialRunlog = components['schemas']['TrialRunlog']
export type RunlogRecord = components['schemas']['RunlogRecord']

export const RUNS_KEY = ['runs'] as const

/** The whole run history, newest started_at first. */
export function useRuns() {
  return useQuery({
    queryKey: RUNS_KEY,
    queryFn: async () => {
      const { data } = await api.GET('/api/runs')
      return data
    },
  })
}

/** Runs on one dataset version, newest first. */
export function useDatasetRuns(dataset: string, version: string) {
  return useQuery({
    queryKey: [...RUNS_KEY, 'dataset', dataset, version],
    enabled: dataset !== '',
    queryFn: async (): Promise<RunSummary[]> => {
      const { data } = await api.GET('/api/runs', {
        params: { query: { dataset, dataset_version: version } },
      })
      return data ?? []
    },
  })
}

/**
 * Concurrent trial slots left across the service.
 * Keyed under `RUNS_KEY`, so a submission that invalidates the history refetches it too.
 */
export function useRunCapacity() {
  return useQuery({
    queryKey: [...RUNS_KEY, 'capacity'],
    queryFn: async () => {
      const { data } = await api.GET('/api/runs/capacity')
      return data
    },
  })
}

/** Add runs submission; each agent and model combination gets up to `repeats` runs. */
export function useStartRunBatch() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (payload: RunBatchStart): Promise<RunBatchResult> => {
      const { data } = await api.POST('/api/runs/batch', { body: payload })
      // The onResponse middleware throws on errors, so the body is present here.
      return data as RunBatchResult
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: RUNS_KEY })
    },
    // A capacity rejection means another run took the slots meanwhile, so reload the limit.
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: [...RUNS_KEY, 'capacity'] })
    },
  })
}

/** Stop a running run. It stays in the history as stopped and its outputs are kept. */
export function useStopRun() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (id: string): Promise<RunDetail> => {
      const { data } = await api.POST('/api/runs/{id}/stop', { params: { path: { id } } })
      // The onResponse middleware throws on errors, so the body is present here.
      return data as RunDetail
    },
    onSuccess: (stopped, id) => {
      queryClient.setQueryData([...RUNS_KEY, id], stopped)
      void queryClient.invalidateQueries({ queryKey: RUNS_KEY, exact: true })
      // The Agent detail also lists this run (`useAgentRuns`);
      // refetch it so both show the same status.
      void queryClient.invalidateQueries({ queryKey: AGENTS_KEY })
    },
  })
}

/**
 * Delete one repeat. The server stops it first if it is running, and removes an emptied Run.
 * Stored outputs are kept.
 */
export function useDeleteRun(onDeleted: () => void) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (id: string) => {
      await api.DELETE('/api/runs/{id}', { params: { path: { id } } })
    },
    onSuccess: (_data, id) => {
      onDeleted()
      // Otherwise the Run screen would render from the
      // old list and read the deleted repeat's results.
      queryClient.setQueryData<RunSummary[]>(RUNS_KEY, (list) =>
        list?.filter((run) => run.id !== id),
      )
      void queryClient.invalidateQueries({ queryKey: RUNS_KEY, exact: true })
      void queryClient.invalidateQueries({ queryKey: AGENTS_KEY })
    },
  })
}

/**
 * Action on one Run as shown on screen (a server run group), apart from `/api/runs/{id}`.
 * Deleting actions drop the deleted details from the cache so they are not requested again.
 */
function useVariantMutation<T, A = void>(
  run: (variantId: string, arg: A) => Promise<T>,
  { removes = false }: { removes?: boolean } = {},
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ variantId, arg }: { variantId: string; arg: A }) => run(variantId, arg),
    onSuccess: (_data, { variantId }) => {
      const members = (queryClient.getQueryData<RunSummary[]>(RUNS_KEY) ?? []).filter(
        (member) => member.variant_id === variantId,
      )
      for (const { id } of members) {
        const queryKey = [...RUNS_KEY, id]
        if (removes) queryClient.removeQueries({ queryKey })
        else void queryClient.invalidateQueries({ queryKey })
      }
      void queryClient.invalidateQueries({ queryKey: RUNS_KEY, exact: true })
      void queryClient.invalidateQueries({ queryKey: AGENTS_KEY })
    },
  })
}

/** Stop every running repeat. */
export function useStopVariant() {
  return useVariantMutation(async (id) => {
    const { data } = await api.POST('/api/run-variants/{id}/stop', { params: { path: { id } } })
    return data as RunSummary[]
  })
}

/** Delete every repeat and fork. Stored outputs are kept. */
export function useDeleteVariant() {
  return useVariantMutation(
    async (id) => {
      await api.DELETE('/api/run-variants/{id}', { params: { path: { id } } })
    },
    { removes: true },
  )
}

/** Replace the tags of every repeat with the same list. */
export function useUpdateVariantTags() {
  return useVariantMutation(async (id, tags: string[]) => {
    const { data } = await api.PATCH('/api/run-variants/{id}', {
      params: { path: { id } },
      body: { tags },
    })
    return data as RunSummary[]
  })
}

/** Add one more queued repeat with the same settings. */
export function useAddRepeat() {
  return useVariantMutation(async (id) => {
    const { data } = await api.POST('/api/run-variants/{id}/repeats', {
      params: { path: { id } },
    })
    return data as RunDetail
  })
}

/** Poll interval for unfinished runs. Screen text quotes this value. */
export const RUNNING_POLL_MS = 10_000

export function useRun(id: string, { poll = true }: { poll?: boolean } = {}) {
  return useQuery({
    queryKey: [...RUNS_KEY, id],
    queryFn: async (): Promise<RunDetail | null> => {
      const { data } = await api.GET('/api/runs/{id}', { params: { path: { id } } })
      return data ?? null
    },
    // Requesting the summary is what updates status on the server; finished runs stop polling.
    // Callers that read the value once turn polling off, since each call queries the cluster.
    refetchInterval: (query) => {
      const run = query.state.data
      return poll && run && isUnfinished(run) ? RUNNING_POLL_MS : false
    },
  })
}

/**
 * Statuses with nothing left to update; the same set
 * as TERMINAL in the server's `services/runs.py`.
 */
const TERMINAL: RunSummary['status'][] = ['completed', 'failed', 'stopped']

/** A run that has not finished; unrelated to react-query's isPending. */
export function isUnfinished(run: Pick<RunSummary, 'status'>) {
  return !TERMINAL.includes(run.status)
}

/**
 * Update unfinished rows on demand and refetch the list.
 * The list API does not update status, so each unfinished row's summary is requested once.
 */
export function useRefreshRuns() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (runs: RunSummary[]) => {
      await Promise.allSettled(
        runs
          .filter(isUnfinished)
          .map((run) => api.GET('/api/runs/{id}', { params: { path: { id: run.id } } })),
      )
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: RUNS_KEY }),
  })
}

/**
 * Per-problem scoring results, fetched apart so the rest of the screen survives a failure.
 * The file appears when the run ends; pass `enabled` false while running to avoid polling 404s.
 */
export function useRunResults(id: string, enabled = true) {
  return useQuery({
    queryKey: [...RUNS_KEY, id, 'results'],
    queryFn: async (): Promise<ProblemResult[]> => {
      const { data } = await api.GET('/api/runs/{id}/results', { params: { path: { id } } })
      return data ?? []
    },
    enabled,
  })
}

/** Failure cause label per task; refetched as each trial of a running run gets one. */
export function useRunCauses(id: string, live: boolean) {
  return useQuery({
    queryKey: [...RUNS_KEY, id, 'causes'],
    queryFn: async (): Promise<Partial<Record<string, AnalysisCause>>> => {
      const { data } = await api.GET('/api/runs/{id}/causes', { params: { path: { id } } })
      return data ?? {}
    },
    refetchInterval: live ? RUNNING_POLL_MS : false,
  })
}

/** Live callers poll; run detail also reads saved stage times once after termination. */
export function useRunProgress(id: string, enabled = true, poll = true) {
  return useQuery({
    queryKey: [...RUNS_KEY, id, 'progress'],
    // A 404 means this run has not published progress yet, so it resolves to null instead of an error. As
    // an error, react-query would reset to pending on every poll while data is missing and the screen would flicker.
    queryFn: async (): Promise<RunProgress | null> => {
      try {
        const { data } = await api.GET('/api/runs/{id}/progress', { params: { path: { id } } })
        return data ?? null
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null
        throw error
      }
    },
    refetchInterval: poll ? RUNNING_POLL_MS : false,
    refetchOnMount: poll ? true : 'always',
    // The client's default retry already skips 4xx (queryClient's shouldRetry), but polling runs on top of it.
    retry: false,
    enabled,
  })
}

/**
 * Trial results of one problem, fetched apart from the
 * summary so the rest of the screen survives a failure.
 */
export function useProblem(id: string, task: string) {
  return useQuery({
    queryKey: [...RUNS_KEY, id, 'problems', task],
    queryFn: async (): Promise<ProblemDetail | null> => {
      const { data } = await api.GET('/api/runs/{id}/problems', {
        params: { path: { id }, query: { task } },
      })
      return data ?? null
    },
  })
}

/**
 * Output files left by this problem's trials.
 * Refetched while running because `verifier/` appears only after scoring.
 */
export function useProblemFiles(id: string, task: string, live = false) {
  return useQuery({
    refetchInterval: live ? RUNNING_POLL_MS : false,
    queryKey: [...RUNS_KEY, id, 'problems', task, 'files'],
    queryFn: async (): Promise<TrialFile[]> => {
      const { data } = await api.GET('/api/runs/{id}/problems/files', {
        params: { path: { id }, query: { task } },
      })
      return data ?? []
    },
  })
}

/** Content of one trial output file, fetched only for the selected file. */
export function useProblemRaw(id: string, task: string, path: string | null) {
  return useQuery({
    enabled: Boolean(path),
    queryKey: [...RUNS_KEY, id, 'problems', task, 'raw', path],
    queryFn: async (): Promise<string> => {
      const { data } = await api.GET('/api/runs/{id}/problems/raw', {
        params: { path: { id }, query: { task, path: path as string } },
      })
      return data?.content ?? ''
    },
  })
}

/**
 * Trace of one trial, fetched apart from the run summary
 * so a slow or failed trace leaves the header up.
 */
export function useTrace(runId: string, trial: string, live = false) {
  return useQuery({
    // An address without a trial would only get a 422.
    enabled: Boolean(runId && trial),
    // Spans keep arriving while a run is going, so refetch or the screen looks frozen.
    refetchInterval: live ? RUNNING_POLL_MS : false,
    queryKey: [...RUNS_KEY, runId, 'trace', trial],
    queryFn: async (): Promise<SpanTrace | null> => {
      const { data } = await api.GET('/api/runs/{id}/trace', {
        params: { path: { id: runId }, query: { trial } },
      })
      return data ?? null
    },
  })
}

/**
 * Execution log of a trial, read once when the Run log tab opens.
 * It is uploaded only after the trial ends, so polling it with the trace would be wasted.
 */
export function useRunlog(runId: string, trial: string, enabled: boolean) {
  return useQuery({
    enabled: enabled && Boolean(runId && trial),
    queryKey: [...RUNS_KEY, runId, 'runlog', trial],
    queryFn: async (): Promise<TrialRunlog | null> => {
      const { data } = await api.GET('/api/runs/{id}/trace/runlog', {
        params: { path: { id: runId }, query: { trial } },
      })
      return data ?? null
    },
  })
}

/**
 * Spans a fork trial inherited from its original run, shown before that trial's trace.
 * Ancestors are finished and each call reads all their spans, so cached data is never refreshed.
 */
export function useInheritedSpans(runId: string, trial: string, enabled: boolean) {
  return useQuery({
    enabled: enabled && Boolean(runId && trial),
    staleTime: 'static',
    queryKey: [...RUNS_KEY, runId, 'trace', trial, 'inherited'],
    queryFn: async (): Promise<SpanNode[]> => {
      const { data } = await api.GET('/api/runs/{id}/trace/inherited', {
        params: { path: { id: runId }, query: { trial } },
      })
      return data ?? []
    },
  })
}

export type RunLog = components['schemas']['RunLog']

/**
 * A run's log, read only once its folded panel opens.
 *
 * Until the runner stores `job.log`, a `kubernetes` deployment answers with the runner pod's
 * latest lines, so an unfinished run reads it again on the run's own interval.
 */
export function useRunLog(id: string, enabled: boolean, live = false) {
  return useQuery({
    enabled,
    queryKey: [...RUNS_KEY, id, 'log'],
    queryFn: async (): Promise<RunLog> => {
      const { data } = await api.GET('/api/runs/{id}/log', { params: { path: { id } } })
      return data ?? { content: '' }
    },
    refetchInterval: live ? RUNNING_POLL_MS : false,
    // The panel remounts when the run's status changes. A run that just ended has stored its
    // full job.log, which the pod lines read seconds before must not stand in for.
    refetchOnMount: 'always',
  })
}
