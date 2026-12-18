import { useQueries } from '@tanstack/react-query'

import { ApiError, api } from '@/api/client'
import {
  isUnfinished,
  RUNS_KEY,
  type AnalysisCause,
  type ProblemResult,
  type RunProgress,
  type RunSummary,
} from '@/api/queries/runs'
import { taskName } from '@/routes/runs/format'
import { gradedStatus, liveStatus, type ProblemState } from '@/routes/runs/problem/state'

export type RepeatProblems = {
  /**
   * Last task segment → state. Output tasks are
   * `<suite>/<task>` and tasksets hold only the segment.
   */
  states: Map<string, ProblemState>
  /** Last task segment → scored reward, written in cells of runs not scored by pass rate. */
  rewards: Map<string, number>
  /** Last task segment → name as received; the server finds problems only by that name. */
  tasks: Map<string, string>
  causes: Partial<Record<string, AnalysisCause>>
  isPending: boolean
  /**
   * The error when a finished repeat's results, or a running repeat's progress, were never
   * received, so its cells are not drawn as not run or queued. null once data arrived.
   */
  error: Error | null
}

/**
 * Per-problem state and failure cause of each repeat, sharing cache keys with the
 * repeat screen (`useRunResults`, `useRunProgress`, `useRunCauses`).
 */
export function useRepeatProblems(repeats: RunSummary[]): RepeatProblems[] {
  const results = useQueries({
    queries: repeats.map((run) => ({
      queryKey: [...RUNS_KEY, run.id, 'results'],
      enabled: !isUnfinished(run),
      queryFn: async (): Promise<ProblemResult[]> => {
        const { data } = await api.GET('/api/runs/{id}/results', {
          params: { path: { id: run.id } },
        })
        return data ?? []
      },
    })),
  })
  const progress = useQueries({
    queries: repeats.map((run) => ({
      queryKey: [...RUNS_KEY, run.id, 'progress'],
      enabled: run.status === 'running',
      retry: false,
      // Same as useRunProgress: a 404 means no progress was published yet, not a failure.
      queryFn: async (): Promise<RunProgress | null> => {
        try {
          const { data } = await api.GET('/api/runs/{id}/progress', {
            params: { path: { id: run.id } },
          })
          return data ?? null
        } catch (error) {
          if (error instanceof ApiError && error.status === 404) return null
          throw error
        }
      },
    })),
  })
  const causes = useQueries({
    queries: repeats.map((run) => ({
      queryKey: [...RUNS_KEY, run.id, 'causes'],
      enabled: run.status !== 'queued',
      queryFn: async (): Promise<Partial<Record<string, AnalysisCause>>> => {
        const { data } = await api.GET('/api/runs/{id}/causes', {
          params: { path: { id: run.id } },
        })
        return data ?? {}
      },
    })),
  })
  return repeats.map((run, index) => {
    const states = new Map<string, ProblemState>()
    const rewards = new Map<string, number>()
    const tasks = new Map<string, string>()
    const put = (task: string, state: ProblemState, reward: number | null | undefined) => {
      states.set(taskName(task), state)
      if (state === 'scored' && reward != null) rewards.set(taskName(task), reward)
      tasks.set(taskName(task), task)
    }
    if (isUnfinished(run)) {
      for (const trial of progress[index].data?.trials ?? [])
        put(trial.task, liveStatus(trial, run.scoring).state, trial.reward)
    } else {
      for (const problem of results[index].data ?? [])
        put(
          problem.task,
          gradedStatus(problem.reward, problem.resolved, run.scoring).state,
          problem.reward,
        )
    }
    const byName: Partial<Record<string, AnalysisCause>> = {}
    for (const [task, cause] of Object.entries(causes[index].data ?? {}))
      byName[taskName(task)] = cause
    return {
      states,
      rewards,
      tasks,
      causes: byName,
      isPending:
        (!isUnfinished(run) && results[index].isLoading) ||
        (run.status === 'running' && progress[index].isLoading),
      error: isUnfinished(run)
        ? run.status === 'running' && progress[index].data === undefined
          ? progress[index].error
          : null
        : results[index].data !== undefined
          ? null
          : results[index].error,
    }
  })
}

/** Failure cause name on screen, with underscores turned into spaces. */
export function causeLabelOf(cause: string) {
  return cause.replaceAll('_', ' ')
}
