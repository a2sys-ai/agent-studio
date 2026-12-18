import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, ApiError } from '@/api/client'
import type { components } from '@/api/generated'
import type { RunSummary } from '@/api/queries/runs'

/**
 * An Agent has a globally unique name and can be linked into many Experiments.
 * experiment_id, run_count and archived_at describe the link to the requested Experiment.
 */
export type Agent = components['schemas']['AgentRead']
export type AgentCreate = components['schemas']['AgentCreate']
export type AgentUpdate = components['schemas']['AgentUpdate']
export type Commit = components['schemas']['CommitRead']
export type Runtime = components['schemas']['RuntimeRead']
export type SharedAgent = components['schemas']['SharedAgentRead']
export type AgentLinkRefusal = components['schemas']['AgentLinkRefusal']

/** Runtime selected by default. The server's `RUNTIMES` table owns the list of runtimes. */
export const DEFAULT_RUNTIME = 'terminus-2'

/**
 * Runtimes left out of the list when registering a new agent.
 * Agents and runs that already use them still open and run, so the server keeps them.
 */
export const UNLISTED_RUNTIMES = ['deepseek-harness']

/**
 * Groups of the runtime list when registering a new agent, in display order.
 * A runtime goes into a group by its `requires_repo`, so a runtime added on the server lands in the right one.
 */
export const RUNTIME_GROUPS = [
  { title: 'Your repository', requiresRepo: true },
  { title: 'Built into Harbor', requiresRepo: false },
] as const

// Names shown in the runtime list in place of the runtime name. The stored and sent value stays the name.
const RUNTIME_LABELS: Record<string, string> = { acp: 'ACP agent' }

/** The name a runtime is listed under when registering a new agent. */
export function runtimeLabel(name: string): string {
  return Object.hasOwn(RUNTIME_LABELS, name) ? RUNTIME_LABELS[name] : name
}

export const AGENTS_KEY = ['agents'] as const
// Active and Archived are separate requests with separate caches; a change refetches both.
const AGENTS_LIST_KEY = [...AGENTS_KEY, 'list'] as const

/**
 * Runtimes this deployment can run, and which form fields each one shows.
 * The list comes from the server so that the form never offers a runtime the server would reject.
 */
export function useRuntimes() {
  return useQuery({
    queryKey: [...AGENTS_KEY, 'runtimes'],
    staleTime: Infinity,
    queryFn: async (): Promise<Runtime[]> => {
      const { data } = await api.GET('/api/runtimes')
      return data ?? []
    },
  })
}

/**
 * One-line identity of an Agent, shared by every screen that shows it.
 * Runtimes without a repo have empty repo and branch, so the runtime name stands in for them.
 */
export function identityOf(agent: Agent): string {
  return agent.repo ? `${agent.repo} @ ${agent.branch}` : agent.runtime
}

/** The runtime entry with that name; undefined until the list loads or for an unknown name. */
export function runtimeOf(runtimes: Runtime[] | undefined, name: string | null | undefined) {
  return runtimes?.find((runtime) => runtime.name === name)
}

/**
 * Agents that are not archived by default; with `archived`, only archived ones.
 * The server never mixes the two.
 */
export function useAgents(archived: boolean, experimentId: string) {
  return useQuery({
    queryKey: [...AGENTS_LIST_KEY, { archived, experimentId }],
    queryFn: async (): Promise<Agent[]> => {
      const { data } = await api.GET('/api/experiments/{experiment_id}/agents', {
        params: { path: { experiment_id: experimentId }, query: { archived } },
      })
      return data ?? []
    },
  })
}

/** Keyed under the list so that requests changing links refetch it too. */
export function useSharedAgents() {
  return useQuery({
    queryKey: [...AGENTS_LIST_KEY, 'shared'],
    queryFn: async (): Promise<SharedAgent[]> => {
      const { data } = await api.GET('/api/agents')
      return data ?? []
    },
  })
}

export function refusalsOf(error: unknown): AgentLinkRefusal[] {
  if (!(error instanceof ApiError) || !Array.isArray(error.detail)) return []
  return error.detail as AgentLinkRefusal[]
}

export function useAddAgents(experimentId: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (agentIds: string[]): Promise<Agent[]> => {
      const { data } = await api.POST('/api/experiments/{experiment_id}/agent-links', {
        params: { path: { experiment_id: experimentId } },
        body: { agent_ids: agentIds },
      })
      return data ?? []
    },
    // Refetch even on failure so the list shows links made or removed in the meantime.
    onSettled: () => queryClient.invalidateQueries({ queryKey: AGENTS_LIST_KEY }),
  })
}

/** The Agent as seen from that Experiment; 404 when they are not linked. */
const agentKey = (experimentId: string, agentId: string) =>
  [...AGENTS_KEY, experimentId, agentId] as const

export function useAgent(experimentId: string, agentId: string) {
  return useQuery({
    queryKey: agentKey(experimentId, agentId),
    // The Run screen calls this with an empty id for runs without an Agent.
    enabled: agentId !== '',
    queryFn: async (): Promise<Agent | null> => {
      const { data } = await api.GET('/api/experiments/{experiment_id}/agents/{agent_id}', {
        params: { path: { experiment_id: experimentId, agent_id: agentId } },
      })
      return data ?? null
    },
  })
}

export function useCreateAgent(experimentId: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (payload: AgentCreate): Promise<Agent> => {
      const { data } = await api.POST('/api/experiments/{experiment_id}/agents', {
        params: { path: { experiment_id: experimentId } },
        body: payload,
      })
      // The onResponse middleware throws on errors, so the body is present here.
      return data as Agent
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: AGENTS_LIST_KEY })
    },
  })
}

/**
 * Branch choices for Add agent.
 * Not requested until `repo` looks like owner/name, since the server would reject it.
 */
export function useBranches(repo: string) {
  const wellFormed = /^[\w.-]+\/[\w.-]+$/.test(repo)

  return useQuery({
    queryKey: ['github-branches', repo],
    enabled: wellFormed,
    queryFn: async (): Promise<string[]> => {
      const { data } = await api.GET('/api/github/branches', {
        params: { query: { repo } },
      })
      return data ?? []
    },
  })
}

export function useUpdateAgent(experimentId: string, agentId: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (payload: AgentUpdate): Promise<Agent> => {
      const { data } = await api.PATCH('/api/experiments/{experiment_id}/agents/{agent_id}', {
        params: { path: { experiment_id: experimentId, agent_id: agentId } },
        body: payload,
      })
      return data as Agent
    },
    onSuccess: (agent) => {
      // The name and description also show under other Experiments, so refetch those too.
      queryClient.setQueryData(agentKey(experimentId, agentId), agent)
      void queryClient.invalidateQueries({ queryKey: AGENTS_KEY })
    },
  })
}

/**
 * Remove the Agent from the Experiment: unlink it when it has no runs there, archive it otherwise.
 * `force` also deletes its runs there; the server answers 409 while any of them is unfinished.
 */
export function useDeleteAgent(experimentId: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({ id, force = false }: { id: string; force?: boolean }): Promise<void> => {
      await api.DELETE('/api/experiments/{experiment_id}/agents/{agent_id}', {
        params: { path: { experiment_id: experimentId, agent_id: id }, query: { force } },
      })
    },
    onSuccess: (_result, { id, force }) => {
      queryClient.removeQueries({ queryKey: agentKey(experimentId, id) })
      void queryClient.invalidateQueries({ queryKey: AGENTS_LIST_KEY })
      // Only a forced delete removes runs; archiving keeps them.
      if (force) {
        void queryClient.invalidateQueries({ queryKey: ['runs'] })
        void queryClient.invalidateQueries({ queryKey: ['insights'] })
      }
    },
  })
}

export function useRestoreAgent(experimentId: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (agentId: string): Promise<Agent> => {
      const { data } = await api.POST(
        '/api/experiments/{experiment_id}/agents/{agent_id}/restore',
        {
          params: { path: { experiment_id: experimentId, agent_id: agentId } },
        },
      )
      return data as Agent
    },
    onSuccess: (agent) => {
      queryClient.setQueryData(agentKey(experimentId, agent.id), agent)
      void queryClient.invalidateQueries({ queryKey: AGENTS_LIST_KEY })
    },
  })
}

// Commits come from the Agent's repo and branch, so the key leaves the Experiment out.
const commitsKey = (agentId: string, include: string, page = 1) =>
  [...AGENTS_KEY, agentId, 'commits', include, page] as const

async function fetchCommits(
  experimentId: string,
  agentId: string,
  include: string,
  page = 1,
): Promise<Commit[]> {
  const { data } = await api.GET('/api/experiments/{experiment_id}/agents/{agent_id}/commits', {
    params: {
      path: { experiment_id: experimentId, agent_id: agentId },
      query: { ...(include === '' ? {} : { include }), ...(page === 1 ? {} : { page }) },
    },
  })
  return data ?? []
}

/**
 * Commit history. `include` asks for one commit outside the recent list; `page` goes further back.
 * Only registered-branch commits come back, so one missing even via `include` cannot run here.
 */
export function useAgentCommits(experimentId: string, agentId: string, include = '', page = 1) {
  return useQuery({
    queryKey: commitsKey(agentId, include, page),
    // Callers pass an empty id before an Agent is chosen or when there is nothing more to load.
    enabled: agentId !== '',
    queryFn: () => fetchCommits(experimentId, agentId, include, page),
  })
}

/**
 * Commit lists for several agents at once, in the same order as `requests`.
 */
export function useAgentCommitLists(
  requests: { experimentId: string; agentId: string; include?: string; page?: number }[],
) {
  return useQueries({
    queries: requests.map(({ experimentId, agentId, include = '', page = 1 }) => ({
      queryKey: commitsKey(agentId, include, page),
      queryFn: () => fetchCommits(experimentId, agentId, include, page),
    })),
  })
}

/**
 * Commit sha to message for agents with a repo.
 * Shares cache keys with `useAgentCommits`, so lists loaded by the agent detail are reused.
 */
export function useCommitMessages(agents: Agent[]): Map<string, string> {
  return useQueries({
    queries: agents
      .filter((agent) => agent.repo !== '')
      .map((agent) => ({
        queryKey: commitsKey(agent.id, ''),
        queryFn: () => fetchCommits(agent.experiment_id, agent.id, ''),
      })),
    combine: (results) =>
      new Map(
        results.flatMap((result) =>
          (result.data ?? []).map((commit) => [commit.sha, commit.message] as const),
        ),
      ),
  })
}

/**
 * Option names LiteLLM drops for each picked model, in the order of `requests`.
 * This only feeds a warning, so on failure there is no data and the screen shows none.
 */
export function useOptionDrops(
  requests: { runtime: string; models: string[]; agentOptions: Record<string, unknown> }[],
) {
  return useQueries({
    queries: requests.map(({ runtime, models, agentOptions }) => ({
      queryKey: [...AGENTS_KEY, 'runtimes', runtime, 'option-drops', models, agentOptions],
      enabled: models.length > 0 && Object.keys(agentOptions).length > 0,
      staleTime: Infinity,
      retry: false,
      queryFn: async (): Promise<Record<string, string[]>> => {
        const { data } = await api.POST('/api/runtimes/{name}/option-drops', {
          params: { path: { name: runtime } },
          body: { models, agent_options: agentOptions },
        })
        return data?.drops ?? {}
      },
    })),
  })
}

/** Runs of this Agent in that Experiment. */
export function useAgentRuns(experimentId: string, agentId: string) {
  return useQuery({
    queryKey: [...agentKey(experimentId, agentId), 'runs'],
    queryFn: async (): Promise<RunSummary[]> => {
      const { data } = await api.GET('/api/experiments/{experiment_id}/agents/{agent_id}/runs', {
        params: { path: { experiment_id: experimentId, agent_id: agentId } },
      })
      return data ?? []
    },
  })
}
