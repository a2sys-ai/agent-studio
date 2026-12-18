import { useQueries, useQueryClient } from '@tanstack/react-query'
import { useMemo } from 'react'

import { api } from '@/api/client'
import type { Rollout } from '@/api/queries/rollouts'
import { isUnfinished, useRunProgress, useRunResults, type RunSummary } from '@/api/queries/runs'
import { LABEL_TRIAL } from '@/routes/fork/format'
import { stepKey } from '@/routes/trace/steps'
import type { ScoreConfig } from '@/api/queries/runs'
import { gradedOf } from '@/routes/runs/format'
import { SCORE_STATUS_TONE } from '@/routes/runs/scoring'

/**
 * Queries following the fork lineage, sharing keys and cache with `useRollout` and
 * `useRolloutForks`. The depth is unknown, so each loaded level asks for the next.
 */
const forksKey = (id: string) => ['rollouts', id, 'forks'] as const
const rolloutKey = (id: string) => ['rollouts', id] as const

/** Polling interval while a fork is unfinished; same as the server's fork sync interval. */
const FORK_POLL_MS = 60_000

export const isLiveFork = (rollout: Rollout) =>
  rollout.status === 'queued' || rollout.status === 'running'

/**
 * Every fork below this rollout, parents before children and siblings oldest first.
 * Hooks cannot run in a loop, so all levels go through a single useQueries.
 */
export function useForkTree(rootId: string | null): Rollout[] {
  const client = useQueryClient()
  const ids: string[] = []
  const walk = (id: string) => {
    ids.push(id)
    for (const child of client.getQueryData<Rollout[]>(forksKey(id)) ?? []) walk(child.id)
  }
  if (rootId) walk(rootId)
  const results = useQueries({
    queries: ids.map((id) => ({
      queryKey: forksKey(id),
      queryFn: () => fetchForks(id),
      refetchInterval: (query: { state: { data?: Rollout[] } }) =>
        query.state.data?.some(isLiveFork) ? FORK_POLL_MS : false,
    })),
  })
  const signature = results.map((one) => one.dataUpdatedAt).join(',')
  return useMemo(() => {
    const byParent = new Map(ids.map((id, index) => [id, results[index]?.data ?? []]))
    const out: Rollout[] = []
    const collect = (id: string) => {
      for (const child of [...(byParent.get(id) ?? [])].reverse()) {
        out.push(child)
        collect(child.id)
      }
    }
    if (rootId) collect(rootId)
    return out
    // The query result array is new on every render, so changes are tracked by fetch time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rootId, signature])
}

async function fetchForks(id: string): Promise<Rollout[]> {
  const { data } = await api.GET('/api/rollouts/{rollout_id}/forks', {
    params: { path: { rollout_id: id } },
  })
  return data ?? []
}

/**
 * Lineage from this rollout back to the original trial:
 * itself first, the original trial's rollout last.
 */
export function useRolloutChain(id: string | null): Rollout[] {
  const client = useQueryClient()
  const ids: string[] = []
  let current: string | null | undefined = id
  while (current && !ids.includes(current)) {
    ids.push(current)
    current = client.getQueryData<Rollout | null>(rolloutKey(current))?.forked_from?.rollout_id
  }
  const results = useQueries({
    queries: ids.map((one) => ({ queryKey: rolloutKey(one), queryFn: () => fetchRollout(one) })),
  })
  const chain: Rollout[] = []
  for (const result of results) {
    if (!result.data) break
    chain.push(result.data)
  }
  return chain
}

async function fetchRollout(id: string): Promise<Rollout | null> {
  const { data } = await api.GET('/api/rollouts/{rollout_id}', {
    params: { path: { rollout_id: id } },
  })
  return data ?? null
}

/**
 * Step where the right fork branched from the left, or the earliest branch point along the
 * lineage when the left is the original trial. Before it both records are the same.
 */
export function forkPointOf(
  fork: Rollout,
  base: Rollout | null,
  byId: ReadonlyMap<string, Rollout>,
) {
  let point = fork.forked_from
  let current: Rollout | undefined = fork
  while (current?.forked_from && current.forked_from.rollout_id !== base?.id) {
    const parent = byId.get(current.forked_from.rollout_id)
    if (!parent?.forked_from) break
    if (point && stepKey(parent.forked_from) < stepKey(point)) point = parent.forked_from
    current = parent
  }
  return point ? { part: point.part, step_id: point.step_id } : null
}

export const FORK_STATUS_TONE = {
  resolved: 'good',
  failed: 'crit',
  running: 'primary',
  queued: 'warn',
} as const

/**
 * Result pill text and color of a fork, following the original run's dataset rule (`gradedOf`).
 * Unknown score settings count as pass rate.
 */
export function forkResultOf(
  rollout: Rollout,
  scoring: ScoreConfig | null | undefined,
): { label: string; tone: 'good' | 'crit' | 'warn' | 'primary' | 'muted' } {
  if (rollout.status !== 'completed' || rollout.reward == null) {
    const status = rollout.status === 'completed' ? 'failed' : rollout.status
    return { label: status, tone: FORK_STATUS_TONE[status] ?? 'muted' }
  }
  const config = scoring ?? null
  const threshold = config ? config.pass_threshold : 1
  const passed = threshold != null && rollout.reward >= threshold
  if (!config)
    return passed ? { label: 'resolved', tone: 'good' } : { label: 'failed', tone: 'crit' }
  const graded = gradedOf(rollout.reward, passed, config)
  return { label: graded.status, tone: SCORE_STATUS_TONE[graded.tone] }
}

/**
 * Trial name of a fork run: from rollout labels when finished, from progress while running,
 * and from per-problem results in between.
 */
export function useForkTrial(run: RunSummary | null | undefined, rollout: Rollout | null) {
  const live = run ? isUnfinished(run) : false
  const progress = useRunProgress(run?.id ?? '', Boolean(run) && live)
  const results = useRunResults(
    run?.id ?? '',
    Boolean(run) && !live && !rollout?.labels[LABEL_TRIAL],
  )
  return (
    rollout?.labels[LABEL_TRIAL] ??
    (live ? progress.data?.trials[0]?.trial : results.data?.[0]?.trial_name) ??
    null
  )
}
