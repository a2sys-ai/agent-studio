import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { ApiError, api } from '@/api/client'
import type { components } from '@/api/generated'
import { RUNS_KEY } from '@/api/queries/runs'

/**
 * A rollout is one run of a harness with one model in one environment.
 * A benchmark trial points to one rollout, and forks start from a rollout.
 */
export type Rollout = components['schemas']['RolloutOut']
export type RolloutStep = components['schemas']['StepOut']
export type ForkRequest = components['schemas']['ForkRequest']
export type SpanStep = components['schemas']['SpanStep']

const ROLLOUTS_KEY = ['rollouts'] as const

/**
 * The rollout of that trial, or null while none is registered (the lookup answers 404).
 * Lookup does not register one, so opening a problem screen never creates a rollout.
 */
export function useTrialRollout(runId: string, trial: string | null) {
  return useQuery({
    enabled: Boolean(runId && trial),
    queryKey: [...ROLLOUTS_KEY, 'trial', runId, trial],
    queryFn: async (): Promise<Rollout | null> => {
      try {
        const { data } = await api.GET('/api/runs/{id}/rollout', {
          params: { path: { id: runId }, query: { trial: trial ?? '' } },
        })
        return data ?? null
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null
        throw error
      }
    },
  })
}

/** One rollout; for a fork's source rollout, its labels give the original trial. */
export function useRollout(id: string | null) {
  return useQuery({
    enabled: Boolean(id),
    queryKey: [...ROLLOUTS_KEY, id],
    queryFn: async (): Promise<Rollout | null> => {
      const { data } = await api.GET('/api/rollouts/{rollout_id}', {
        params: { path: { rollout_id: id ?? '' } },
      })
      return data ?? null
    },
  })
}

/** Rollouts forked directly from this one, newest first; polled while any fork is unfinished. */
export function useRolloutForks(id: string | null) {
  return useQuery({
    enabled: Boolean(id),
    queryKey: [...ROLLOUTS_KEY, id, 'forks'],
    queryFn: async (): Promise<Rollout[]> => {
      const { data } = await api.GET('/api/rollouts/{rollout_id}/forks', {
        params: { path: { rollout_id: id ?? '' } },
      })
      return data ?? []
    },
    refetchInterval: (query) =>
      query.state.data?.some((fork) => fork.status === 'queued' || fork.status === 'running')
        ? FORK_POLL_MS
        : false,
  })
}

/**
 * Same as the server's fork sync interval, `SYNC_SECONDS` in `services/runs.py`.
 * Polling faster gets the same answer.
 */
const FORK_POLL_MS = 60_000

/**
 * One step of the record, for the drawer to show the original call and result.
 * A rollout's record never changes and each call reads the whole trajectory, so it is cached.
 */
export function useRolloutStep(id: string | null, step: SpanStep | null) {
  return useQuery({
    enabled: Boolean(id && step),
    staleTime: 'static',
    queryKey: [...ROLLOUTS_KEY, id, 'step', step?.part, step?.step_id],
    queryFn: async (): Promise<RolloutStep | null> => {
      const { data } = await api.GET('/api/rollouts/{rollout_id}/steps/{part}/{step_id}', {
        params: {
          path: { rollout_id: id ?? '', part: step?.part ?? 0, step_id: step?.step_id ?? 0 },
        },
      })
      return data ?? null
    },
  })
}

/** Register that trial as a rollout, or get the existing one. Called when a fork opens. */
export function useRegisterTrialRollout() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ runId, trial }: { runId: string; trial: string }) => {
      const { data } = await api.POST('/api/runs/{id}/rollout', {
        params: { path: { id: runId }, query: { trial } },
      })
      return data as Rollout
    },
    onSuccess: (rollout, { runId, trial }) => {
      queryClient.setQueryData([...ROLLOUTS_KEY, 'trial', runId, trial], rollout)
    },
  })
}

/**
 * Start a fork.
 * Resending the same request with the same `idempotencyKey` returns the first fork.
 */
export function useCreateFork() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      rolloutId,
      request,
      idempotencyKey,
    }: {
      rolloutId: string
      request: ForkRequest
      idempotencyKey: string
    }) => {
      const { data } = await api.POST('/api/rollouts/{rollout_id}/forks', {
        params: { path: { rollout_id: rolloutId }, header: { 'idempotency-key': idempotencyKey } },
        body: request,
      })
      return data as Rollout
    },
    onSuccess: (_fork, { rolloutId }) => {
      void queryClient.invalidateQueries({ queryKey: [...ROLLOUTS_KEY, rolloutId, 'forks'] })
      // Invalidate only the list and capacity.
      // A prefix match would also refetch the open trace and reread every trace file.
      void queryClient.invalidateQueries({ queryKey: RUNS_KEY, exact: true })
      void queryClient.invalidateQueries({ queryKey: [...RUNS_KEY, 'capacity'] })
    },
  })
}
