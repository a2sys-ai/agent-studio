import { useQueries } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { Rollout } from '@/api/queries/rollouts'
import type { RunSummary } from '@/api/queries/runs'
import { LABEL_RUN, LABEL_TASK } from '@/routes/fork/format'
import { taskName } from '@/routes/runs/format'

export type ForkRow = {
  fork: RunSummary
  rollout: Rollout
  /** How many forks away from the original problem; a fork made directly from it is 1. */
  depth: number
}

function useRollouts(ids: string[]) {
  return useQueries({
    // Same keys as `useRollout`, so the Fork screen and the Problem's Forks panel reuse the data.
    queries: ids.map((id) => ({
      queryKey: ['rollouts', id],
      queryFn: async (): Promise<Rollout | null> => {
        const { data } = await api.GET('/api/rollouts/{rollout_id}', {
          params: { path: { rollout_id: id } },
        })
        return data ?? null
      },
    })),
    combine: (results) =>
      new Map(
        results.flatMap((result) => (result.data ? [[result.data.id, result.data] as const] : [])),
      ),
  })
}

/**
 * Forks below each problem of a repeat, keyed by repeat id + last task segment.
 * Rollout labels point to the fork run and the run it branched from.
 */
export function useForkRows(forks: RunSummary[]): Map<string, ForkRow[]> {
  const own = useRollouts(forks.flatMap((fork) => (fork.rollout_id ? [fork.rollout_id] : [])))
  const parentIds = [...own.values()].flatMap((rollout) =>
    rollout.forked_from ? [rollout.forked_from.rollout_id] : [],
  )
  const parents = useRollouts([...new Set(parentIds)])

  const forkByRun = new Map(forks.map((fork) => [fork.id, fork]))
  const sourceOf = (fork: RunSummary) => {
    const rollout = fork.rollout_id ? own.get(fork.rollout_id) : undefined
    const parentId = rollout?.forked_from?.rollout_id
    const parent = parentId ? (own.get(parentId) ?? parents.get(parentId)) : undefined
    return parent?.labels[LABEL_RUN]
  }

  const rows = new Map<string, ForkRow[]>()
  for (const fork of forks) {
    const rollout = fork.rollout_id ? own.get(fork.rollout_id) : undefined
    if (!rollout) continue
    let source = sourceOf(fork)
    let depth = 1
    const seen = new Set([fork.id])
    while (source && forkByRun.has(source) && !seen.has(source)) {
      seen.add(source)
      depth += 1
      source = sourceOf(forkByRun.get(source)!)
    }
    if (!source) continue
    const key = forkKey(source, rollout.labels[LABEL_TASK] ?? '')
    const list = rows.get(key) ?? []
    list.push({ fork, rollout, depth })
    rows.set(key, list)
  }
  for (const list of rows.values())
    list.sort((a, b) => a.depth - b.depth || a.fork.created_at.localeCompare(b.fork.created_at))
  return rows
}

export function forkKey(repeatId: string, task: string) {
  return `${repeatId}\u0000${taskName(task)}`
}
