import { QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Agent, Runtime } from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import type { RunBatchResult, RunSummary } from '@/api/queries/runs'
import type { TaskSetSummary } from '@/api/queries/taskSets'
import { createQueryClient } from '@/app/queryClient'
import { Toaster } from '@/components/ui/toast'
import { ExperimentPage } from '@/routes/experiments/ExperimentPage'
import { createTestQueryClient } from '@/test/queryClient'
import { makeRun } from '@/test/runs'
import { SIGNED_IN_ME } from '@/test/setup'
import ko from '@/locales/ko/experiments.json'
import { tr, trPattern, trText } from '@/test/tr'

const EXPERIMENT: Experiment = {
  id: 'x1',
  name: 'evolve30',
  description: '프롬프트 변경이 성공률을 올리는가',
  owner: 'owner@example.com',
  owner_email: 'owner@example.com',
  visibility: 'public',
  editors: [],
  can: ['view', 'run', 'edit', 'delete_run', 'delete', 'manage_access', 'transfer'],
  notify: false,
  slack_channel: null,
  created_at: '2026-11-01T00:00:00',
}

const agent = (overrides: Partial<Agent>): Agent =>
  ({
    experiment_id: 'x1',
    repo: '',
    branch: '',
    package_dir: '',
    entry_file: '',
    description: '',
    labels: [],
    creator: 'owner@example.com',
    archived_at: null,
    run_count: 0,
    ...overrides,
  }) as Agent

const MINI = agent({
  id: 'a1',
  name: 'mini',
  runtime: 'mini-swe-agent',
  created_at: '2026-11-01T00:00:00',
})
const CODER = agent({
  id: 'a2',
  name: 'coder',
  runtime: 'deepseek-harness',
  repo: 'example/harness',
  branch: 'main',
  created_at: '2026-11-02T00:00:00',
})
const PLANNER = agent({
  id: 'a3',
  name: 'planner',
  runtime: 'deepseek-harness',
  repo: 'example/harness',
  branch: 'planner',
  created_at: '2026-11-03T00:00:00',
})

/** One runtime option row; each test overrides only the version range and warning it needs. */
const option = (overrides: Partial<Runtime['options'][number]>) => ({
  type: 'string',
  choices: [],
  since: null,
  until: null,
  value_since: {},
  numeric: false,
  via_litellm: false,
  checked_by: 'test',
  default: null,
  ...overrides,
})

const RUNTIMES = [
  {
    name: 'mini-swe-agent',
    requires_repo: false,
    takes_version: true,
    resolves_latest_version: true,
    takes_log_level: false,
    takes_entry_file: false,
    options_checked_version: '2.5.0',
    options: [
      option({
        name: 'reasoning_effort',
        choices: ['low', 'medium', 'high', 'xhigh'],
        since: '2.0.0',
        value_since: { xhigh: '2.5.0' },
      }),
      option({ name: 'cost_limit', numeric: true, default: '0' }),
      option({ name: 'max_turns', type: 'integer' }),
    ],
  },
  {
    name: 'terminus-2',
    requires_repo: false,
    takes_version: false,
    resolves_latest_version: false,
    takes_log_level: false,
    takes_entry_file: false,
    options_checked_version: null,
    options: [
      option({ name: 'reasoning_effort', choices: ['low', 'high'], via_litellm: true }),
      option({ name: 'max_turns', type: 'integer' }),
    ],
  },
  {
    name: 'prime-agent',
    requires_repo: false,
    takes_version: true,
    resolves_latest_version: false,
    takes_log_level: false,
    takes_entry_file: false,
    options_checked_version: null,
    options: [],
  },
  {
    name: 'deepseek-harness',
    requires_repo: true,
    takes_version: false,
    takes_log_level: false,
    takes_entry_file: true,
    options_checked_version: null,
    options: [],
  },
] as Runtime[]

/** Two agents never run in this experiment; only tests that need them add them to the list. */
const FRESH = agent({
  id: 'a4',
  name: 'fresh',
  runtime: 'mini-swe-agent',
  created_at: '2026-11-04T00:00:00',
})
const PRIME = agent({
  id: 'a5',
  name: 'prime',
  runtime: 'prime-agent',
  created_at: '2026-11-05T00:00:00',
})
const TERMINUS = agent({
  id: 'a6',
  name: 'term',
  runtime: 'terminus-2',
  created_at: '2026-11-06T00:00:00',
})
let extraAgents: Agent[] = []

const NEWEST = 'b'.repeat(40)
const COMMITS = [
  { sha: NEWEST, message: 'state the turn budget', committed_at: '2026-11-03T00:00:00Z' },
  { sha: 'a'.repeat(40), message: 'init', committed_at: '2026-11-01T00:00:00Z' },
]

const TASK_SET = {
  id: 'ts1',
  name: 'tb2-easy',
  description: '',
  dataset: 'terminal-bench',
  dataset_version: '2.0',
  task_count: 10,
  locked: true,
  archived: false,
  published: true,
  run_count: 0,
  creator: 'owner@example.com',
  created_at: '2026-11-01T00:00:00',
  takes_verifier_model: false,
  takes_reward_check: true,
} as TaskSetSummary

const KEYS = [
  { provider: 'openrouter', base_url: null, key_hint: 'sk-…1', updated_at: '2026-11-01T00:00:00' },
  {
    provider: 'litellm',
    base_url: 'https://gw',
    key_hint: 'sk-…2',
    updated_at: '2026-11-01T00:00:00',
  },
]

const MODELS: Record<string, unknown[]> = {
  openrouter: [
    { id: 'openai/gpt-oss-120b', prompt_usd_per_million: 0.15, completion_usd_per_million: 0.6 },
  ],
  litellm: [{ id: 'z-ai/glm-5.2', prompt_usd_per_million: 0.6, completion_usd_per_million: 2.2 }],
}

const STUDIO_MODELS = [
  { id: 'example/glm-5.3-flash', prompt_usd_per_million: null, completion_usd_per_million: null },
  { id: 'example/glm-5.2', prompt_usd_per_million: null, completion_usd_per_million: null },
]

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

let keys: unknown[] = KEYS
let extraSets: TaskSetSummary[] = []
/** Runs appended to the end of the `/api/runs` list. */
let extraRuns: RunSummary[] = []
/** The option-drops response; null answers with a server error. */
let optionDrops: Record<string, string[]> | null = {}
let olderCommits: unknown[] = []
let studioModelsFail = false
let available = 64
// 여기 든 경로의 목록 조회는 답하지 않거나('pending') 403 으로 실패한다('failed').
let unanswered: Record<string, 'pending' | 'failed'> = {}
let batchResponse: () => Response
let submitted: Record<string, unknown>[] = []
let optionDropBodies: Record<string, unknown>[] = []

/** The Duplicate source: the first repeat of a Run with two repeats, on the older commit of the
 * recent list. */
const SOURCE = makeRun({
  run_id: 'src',
  experiment_id: 'x1',
  agent_id: 'a2',
  agent_name: 'coder',
  agent_runtime: 'deepseek-harness',
  agent_git_sha: 'a'.repeat(40),
  model: 'litellm/z-ai/glm-5.2',
  task_set_id: 'ts1',
  n_concurrent_trials: 2,
  tags: ['sweep'],
  variant_id: 'vsrc',
  status: 'completed',
})

/** A Duplicate source with options chosen; a Run of the mini-swe-agent agent. */
const MINI_SOURCE = makeRun({
  run_id: 'mini-src',
  experiment_id: 'x1',
  agent_id: 'a1',
  agent_name: 'mini',
  agent_runtime: 'mini-swe-agent',
  agent_ref: '2.4.6',
  agent_git_sha: null,
  model: 'litellm/z-ai/glm-5.2',
  task_set_id: 'ts1',
  agent_options: { reasoning_effort: 'low', max_turns: 0 },
  variant_id: 'vmini',
  status: 'completed',
})

/** A source run on a version older than the current one (2.5.0), which does not take
 * reasoning_effort. */
const MINI_OLD_SOURCE = makeRun({
  ...MINI_SOURCE,
  id: 'id-mini-old',
  run_id: 'mini-old',
  agent_ref: '1.5.0',
  agent_options: { reasoning_effort: 'low', max_turns: 0 },
  variant_id: 'vmini-old',
})

/** Runs per combination times the repeat count; one variant is one Run. */
function batchOf(combos: [string, string][], repeats: number): RunSummary[] {
  return combos.flatMap(([agentId, model], i) =>
    Array.from({ length: repeats }, (_, k) =>
      makeRun({
        run_id: `r${i}-${k}`,
        experiment_id: 'x1',
        agent_id: agentId,
        agent_name: agentId === 'a1' ? 'mini' : 'coder',
        agent_ref: agentId === 'a1' ? '2.4.6' : 'main',
        agent_git_sha: agentId === 'a1' ? null : NEWEST,
        model,
        variant_id: `v${i}`,
        status: 'queued',
      }),
    ),
  )
}

afterEach(() => vi.useRealTimers())

beforeEach(() => {
  keys = KEYS
  extraSets = []
  extraRuns = []
  extraAgents = []
  optionDrops = {}
  olderCommits = []
  studioModelsFail = false
  available = 64
  unanswered = {}
  submitted = []
  optionDropBodies = []
  batchResponse = () => json({ batch_id: 'b1', runs: [], failed: null })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = new URL(request.url)
      const path = url.pathname
      if (path === '/api/auth/me') return json(SIGNED_IN_ME)
      if (path === '/api/experiments/x1') return json(EXPERIMENT)
      if (path === '/api/runs/batch') {
        submitted.push(await request.json())
        return batchResponse()
      }
      if (path === '/api/runs/capacity')
        return json({ limit: 64, in_use: 64 - available, available })
      if (path === `/api/runs/${SOURCE.id}`) return json(SOURCE)
      if (path === `/api/runs/${MINI_OLD_SOURCE.id}`) return json(MINI_OLD_SOURCE)
      if (path === '/api/runtimes/terminus-2/option-drops') {
        optionDropBodies.push(await request.json())
        return optionDrops
          ? json({ drops: optionDrops })
          : json({ code: 'internal', message: 'x', request_id: '' }, 500)
      }
      if (path === '/api/runs' && unanswered[path] === 'pending')
        return new Promise<Response>(() => {})
      if (path === '/api/runs' && unanswered[path] === 'failed')
        return json({ code: 'forbidden', message: 'no list' }, 403)
      if (path === '/api/runs')
        return json([
          makeRun({
            run_id: 'old',
            experiment_id: 'x1',
            agent_id: 'a1',
            agent_ref: '2.4.6',
            task_set_id: 'ts1',
            status: 'completed',
          }),
          SOURCE,
          { ...SOURCE, id: 'id-src-2', run_id: 'src-2' },
          ...extraRuns,
        ])
      if (path === '/api/runtimes') return json(RUNTIMES)
      const mode = url.searchParams.get('archived') === 'true' ? undefined : unanswered[path]
      if (mode === 'pending') return new Promise<Response>(() => {})
      if (mode === 'failed') return json({ code: 'forbidden', message: 'no list' }, 403)
      if (path === '/api/experiments/x1/agents')
        return json(
          url.searchParams.get('archived') === 'true' ? [] : [MINI, CODER, PLANNER, ...extraAgents],
        )
      const commits = path.match(/^\/api\/experiments\/x1\/agents\/(a2|a3)\/commits$/)
      if (commits) return json(url.searchParams.get('page') === '2' ? olderCommits : COMMITS)
      if (path === '/api/me/api-keys') return json(keys)
      if (path === '/api/models') return json(MODELS[url.searchParams.get('provider') ?? ''] ?? [])
      if (path === '/api/studio-models')
        return studioModelsFail
          ? json({ code: 'bad_gateway', message: 'x', request_id: '' }, 502)
          : json(STUDIO_MODELS)
      if (path === '/api/task-sets') return json([TASK_SET, ...extraSets])
      if (path === '/api/insights/compare-reports') return json([])
      throw new Error(`stub 되지 않은 요청: ${request.method} ${path}`)
    }),
  )
})

function renderAddRuns(entry = '/experiments/x1?add_runs=1', client = createQueryClient()) {
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/experiments/:experimentId" element={<ExperimentPage />} />
        </Routes>
      </MemoryRouter>
      <Toaster />
    </QueryClientProvider>,
  )
}

async function dialog() {
  return within(await screen.findByRole('dialog', { name: 'Add runs' }))
}

/** Open the `+ Add <noun>` panel, check the names in turn and Apply. */
async function pick(user: ReturnType<typeof userEvent.setup>, noun: string, names: RegExp[]) {
  const d = await dialog()
  await user.click(await d.findByRole('button', { name: `Add ${noun}` }))
  const panel = await screen.findByRole('dialog', { name: `Add ${noun}` })
  for (const name of names) await user.click(await within(panel).findByRole('option', { name }))
  await user.click(within(panel).getByRole('button', { name: 'Apply' }))
}

/** Agent names in the rows; each row has one remove button. */
function rowNames(d: ReturnType<typeof within>) {
  return d
    .queryAllByRole('button', { name: /^Remove (?!model|tag)/ })
    .map((button: HTMLElement) => button.getAttribute('aria-label')!.slice('Remove '.length))
}

/** Press the gear of that agent's row to open its options. */
async function openOptions(user: ReturnType<typeof userEvent.setup>, name: string) {
  const d = await dialog()
  await user.click(await d.findByRole('button', { name: `${name} options` }))
  return within(await screen.findByRole('dialog', { name: `${name} options` }))
}

/**
 * Choose a value in the open list and skip, instead of really waiting, the pause before the
 * LiteLLM warning is asked. Timers set by later lookups also run on the fake clock, so it is
 * restored when the test ends.
 */
async function chooseAndSettle(user: ReturnType<typeof userEvent.setup>, name: string) {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  await user.click(await screen.findByRole('option', { name }))
  await act(() => vi.advanceTimersByTimeAsync(400))
}

/** Choose two agents and two models and set Repeats to 2. */
async function pickTwoByTwo(user: ReturnType<typeof userEvent.setup>) {
  const d = await dialog()
  await d.findByRole('button', { name: 'Remove mini' })
  await pick(user, 'agents', [/coder/])
  await d.findByText(/2 selected/)
  await pick(user, 'models', [/glm-5\.2/])
  const repeats = d.getByLabelText('Repeats')
  await user.clear(repeats)
  await user.type(repeats, '2')
  return d
}

// These tests open dialogs, panels and Selects in turn and can exceed the default 5 seconds on CI.
describe('Add runs', { timeout: 20000 }, () => {
  it('agent 2개와 모델 2개, Repeats 2 로 Start 하면 Run 4개, 실행 8개를 띄우고 Overview 알림 줄로 간다', async () => {
    const user = userEvent.setup()
    batchResponse = () =>
      json({
        batch_id: 'b1',
        runs: batchOf(
          [
            ['a1', 'openrouter/openai/gpt-oss-120b'],
            ['a1', 'litellm/z-ai/glm-5.2'],
            ['a2', 'openrouter/openai/gpt-oss-120b'],
            ['a2', 'litellm/z-ai/glm-5.2'],
          ],
          2,
        ),
        failed: null,
      } satisfies RunBatchResult)
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    expect(d.getByText('executions', { exact: false }).textContent).toContain('8')
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    expect(
      await screen.findByText(
        tr('experiments.page.runsStarted', {
          runs: tr('experiments.page.runCount', { count: 4 }),
          count: 8,
        }),
      ),
    ).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: 'Add runs' })).not.toBeInTheDocument()
    expect(submitted).toHaveLength(1)
    expect(submitted[0]).toMatchObject({
      experiment_id: 'x1',
      agents: [
        { agent_id: 'a1', agent_version: '2.4.6' },
        { agent_id: 'a2', commit_sha: NEWEST },
      ],
      models: ['openrouter/openai/gpt-oss-120b', 'litellm/z-ai/glm-5.2'],
      repeats: 2,
      task_set_id: 'ts1',
      n_concurrent_trials: 4,
    })
  })

  it('조합 하나가 실패하면 결과 화면에 시작한 Run 과 멈춘 agent, 모델, 사유가 보인다', async () => {
    const user = userEvent.setup()
    batchResponse = () =>
      json({
        batch_id: 'b1',
        runs: batchOf(
          [
            ['a1', 'openrouter/openai/gpt-oss-120b'],
            ['a1', 'litellm/z-ai/glm-5.2'],
          ],
          2,
        ),
        failed: {
          index: 1,
          model: 'openrouter/openai/gpt-oss-120b',
          agent_id: 'a2',
          commit_sha: NEWEST,
          agent_version: null,
          agent_options: { run: { max_steps: 5 } },
          harness_selection: { tools: ['bash'], skills: [] },
          code: 'over_capacity',
          message: 'over capacity',
        },
      } satisfies RunBatchResult)
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    const result = await dialog()
    expect(await result.findByText('Run 4개 중 2개를 시작했습니다.')).toBeInTheDocument()
    expect(result.getByText('mini @ 2.4.6 · gpt-oss-120b')).toBeInTheDocument()
    expect(result.getByText('mini @ 2.4.6 · glm-5.2')).toBeInTheDocument()
    expect(result.getByRole('alert')).toHaveTextContent(
      tr('experiments.addRuns.resultStopped', {
        at: 'coder @ bbbbbbb (run · max_steps=5 · harness tools: bash; skills: none) · gpt-oss-120b',
        reason: '동시 실행 한도가 부족합니다.',
      }),
    )
  })

  it('서버에 실행 설정이 없어 거절하면 결과 화면에 관리자에게 문의하라는 사유가 보인다', async () => {
    const user = userEvent.setup()
    // Nothing started, so the server refuses the whole submission instead of returning `failed`.
    batchResponse = () =>
      json({ code: 'not_configured', message: 'bench is not configured.', request_id: '' }, 500)
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    const result = await dialog()
    expect(await result.findByText(tr('common.runRefusal.notConfigured'))).toBeInTheDocument()
  })

  it.each([
    ['model_host_trailing_dot', 'experiments.addRuns.modelHostTrailingDot'],
    ['model_host_not_openable', 'experiments.addRuns.modelHostNotOpenable'],
    ['model_host_missing', 'experiments.addRuns.keyEndpointMissing'],
  ])('shows the fix for the model address refusal %s', async (code, key) => {
    const user = userEvent.setup()
    batchResponse = () => json({ code, message: 'refused', request_id: '' }, 422)
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    const result = await dialog()
    expect(await result.findByText(tr(key))).toBeInTheDocument()
  })

  it('shows the text of a refusal code instead of the general 422 sentence', async () => {
    const user = userEvent.setup()
    batchResponse = () =>
      json(
        {
          code: 'unknown_cluster',
          message: 'This execution cluster is not offered by the deployment.',
          request_id: '',
        },
        422,
      )
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    const result = await dialog()
    expect(await result.findByText(tr('common.apiError.unknownCluster'))).toBeInTheDocument()
    expect(result.queryByText(ko.addRuns.refused)).not.toBeInTheDocument()
  })

  it('keeps the general 422 sentence for a code the language files do not know', async () => {
    const user = userEvent.setup()
    batchResponse = () =>
      json({ code: 'validation_failed', message: 'refused', request_id: '' }, 422)
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    const result = await dialog()
    expect(await result.findByText(ko.addRuns.refused)).toBeInTheDocument()
  })

  it('shows the text of the code a batch stopped at', async () => {
    const user = userEvent.setup()
    batchResponse = () =>
      json({
        batch_id: 'b1',
        runs: batchOf([['a1', 'openrouter/openai/gpt-oss-120b']], 2),
        failed: {
          index: 1,
          model: 'litellm/z-ai/glm-5.2',
          agent_id: 'a1',
          commit_sha: null,
          agent_version: null,
          agent_options: null,
          harness_selection: null,
          code: 'agent_archived',
          message: 'This agent is archived in this experiment. Restore it before submitting a run.',
        },
      } satisfies RunBatchResult)
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    const result = await dialog()
    expect(await result.findByText('Run 4개 중 1개를 시작했습니다.')).toBeInTheDocument()
    expect(result.getByRole('alert')).toHaveTextContent(tr('common.apiError.agentArchived'))
  })

  it('fills the values of a refusal code into its text', async () => {
    const user = userEvent.setup()
    batchResponse = () =>
      json(
        {
          code: 'agent_option_invalid',
          message: 'These options do not fit what the runtime takes: max_turns',
          request_id: '',
          params: { options: 'max_turns' },
        },
        422,
      )
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    const result = await dialog()
    expect(
      await result.findByText(tr('common.apiError.agentOptionInvalid', { options: 'max_turns' })),
    ).toBeInTheDocument()
  })

  it('사유가 둘 이상 겹치면 정책 순서의 첫 사유만 보이고 Start 가 꺼진다', async () => {
    const user = userEvent.setup()
    // Without an openrouter key there is no initially chosen model; no model and Timeout 0 overlap.
    keys = [KEYS[1]]
    renderAddRuns()

    const d = await dialog()
    const timeout = d.getByLabelText('Timeout multiplier')
    await user.clear(timeout)
    await user.type(timeout, '0')

    expect(await d.findByText(tr('experiments.addRuns.ruleModel'))).toBeInTheDocument()
    expect(d.queryByText("'제한 시간 배수' 는 0 보다 큰 수여야 합니다.")).not.toBeInTheDocument()
    expect(d.getByRole('button', { name: 'Start' })).toBeDisabled()
  })

  it('Concurrent trials 를 1 로 줄여도 남은 자리가 모자라면 Concurrent trials 를 줄이라고 안내하지 않는다', async () => {
    const user = userEvent.setup()
    available = 12
    renderAddRuns()

    // 2 agents × 2 models × 2 repeats = 8 runs. Even with Concurrent trials 1, slots are
    // 8 × (1 + 1) = 16.
    const d = await pickTwoByTwo(user)

    expect(
      await d.findByText(tr('experiments.addRuns.ruleCapacity', { available: 12 })),
    ).toBeInTheDocument()
    expect(d.queryByText(/Concurrent trials 를 0 이하로/)).not.toBeInTheDocument()
    expect(d.getByRole('button', { name: 'Start' })).toBeDisabled()
  })

  it('agent 목록을 받기 전에는 agent 가 없다고 적지 않고 Start 를 막는다', async () => {
    unanswered = { '/api/experiments/x1/agents': 'pending' }
    renderAddRuns()
    const d = await dialog()

    expect(
      await d.findAllByText(tr('experiments.addRuns.listLoading', { list: 'agent' })),
    ).not.toHaveLength(0)
    expect(d.queryByText(trPattern('experiments.addRuns.noAgents'))).not.toBeInTheDocument()
    expect(d.getByRole('button', { name: /^Start/ })).toBeDisabled()
  })

  it('agent 목록 조회가 실패하면 실패를 적고 Start 를 막는다', async () => {
    unanswered = { '/api/experiments/x1/agents': 'failed' }
    renderAddRuns()
    const d = await dialog()

    expect(
      await d.findAllByText(
        tr('experiments.addRuns.listFailed', { list: 'agent', message: 'no list' }),
      ),
    ).not.toHaveLength(0)
    expect(d.queryByText(trPattern('experiments.addRuns.noAgents'))).not.toBeInTheDocument()
    expect(d.getByRole('button', { name: /^Start/ })).toBeDisabled()
  })

  it('taskset 목록을 받기 전에는 taskset 이 없다고 적지 않고 Start 를 막는다', async () => {
    unanswered = { '/api/task-sets': 'pending' }
    renderAddRuns()
    const d = await dialog()

    expect(
      await d.findAllByText(tr('experiments.addRuns.listLoading', { list: 'taskset' })),
    ).not.toHaveLength(0)
    expect(d.queryByText(trPattern('experiments.addRuns.noTaskSets'))).not.toBeInTheDocument()
    expect(d.getByRole('button', { name: /^Start/ })).toBeDisabled()
  })

  it('taskset 목록 조회가 실패하면 실패를 적고 Start 를 막는다', async () => {
    unanswered = { '/api/task-sets': 'failed' }
    renderAddRuns()
    const d = await dialog()

    expect(
      await d.findAllByText(
        tr('experiments.addRuns.listFailed', { list: 'taskset', message: 'no list' }),
      ),
    ).not.toHaveLength(0)
    expect(d.queryByText(trPattern('experiments.addRuns.noTaskSets'))).not.toBeInTheDocument()
    expect(d.getByRole('button', { name: /^Start/ })).toBeDisabled()
  })

  it('Run 목록을 받기 전에는 마지막에 쓴 taskset 을 모르므로 Start 를 막는다', async () => {
    unanswered = { '/api/runs': 'pending' }
    renderAddRuns()
    const d = await dialog()

    expect(await d.findByText(/Run 목록을 불러오는 중입니다\./)).toBeInTheDocument()
    expect(d.getByRole('button', { name: /^Start/ })).toBeDisabled()
  })

  it('Run 목록 조회가 실패하면 실패를 적고 Start 를 막는다', async () => {
    unanswered = { '/api/runs': 'failed' }
    renderAddRuns()
    const d = await dialog()

    expect(await d.findByText(/Run 목록을 불러오지 못했습니다\. no list/)).toBeInTheDocument()
    expect(d.getByRole('button', { name: /^Start/ })).toBeDisabled()
  })

  it('요약은 동시 실행 한도를 내부 용어 없이 이번 제출, 남은 수, 전체 한도로 적는다', async () => {
    const user = userEvent.setup()
    available = 12
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await user.clear(d.getByLabelText('Repeats'))
    await user.type(d.getByLabelText('Repeats'), '1')
    // 실행 4개 × (trial 4 + runner 1) = 20.
    expect(
      await d.findByText(
        tr('experiments.addRuns.capacity', {
          slots: 20,
          available: 12,
          limit: 64,
          inUse: 52,
          trials: 4,
        }),
      ),
    ).toBeInTheDocument()
    expect(d.queryByText(/자리/)).not.toBeInTheDocument()
  })

  it('남은 자리가 모자라면 Concurrent trials 를 floor(남은 자리 / 실행 수) − 1 이하로 줄이라고 안내한다', async () => {
    const user = userEvent.setup()
    available = 12
    renderAddRuns()

    const d = await pickTwoByTwo(user)
    await user.clear(d.getByLabelText('Repeats'))
    await user.type(d.getByLabelText('Repeats'), '1')
    // With 4 runs it is floor(12 / 4) − 1 = 2.
    expect(
      await d.findByText(
        tr('experiments.addRuns.ruleCapacityTrials', { available: 12, trials: 2 }),
      ),
    ).toBeInTheDocument()
    expect(d.getByRole('button', { name: 'Start' })).toBeDisabled()
  })

  it('API 키가 없으면 등록된 API 키가 없습니다 대화상자가 한 번 뜨고 Close 뒤 다시 뜨지 않는다', async () => {
    const user = userEvent.setup()
    keys = []
    renderAddRuns()

    const notice = await screen.findByRole('dialog', {
      name: tr('experiments.missingKeyDialog.title'),
    })
    await user.click(within(notice).getByRole('button', { name: 'Close' }))

    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: tr('experiments.missingKeyDialog.title') }),
      ).not.toBeInTheDocument(),
    )
    const d = await dialog()
    await user.clear(d.getByLabelText('Repeats'))
    await user.type(d.getByLabelText('Repeats'), '3')
    expect(
      screen.queryByRole('dialog', { name: tr('experiments.missingKeyDialog.title') }),
    ).not.toBeInTheDocument()
    expect(d.getByText(tr('experiments.addRuns.ruleModel'))).toBeInTheDocument()
  })

  it('Duplicate 로 열면 원본 Run 의 agent, 커밋, 모델, 설정으로 채우고 그대로 제출한다', async () => {
    const user = userEvent.setup()
    renderAddRuns(`/experiments/x1?add_runs=1&from=${SOURCE.id}`)

    // While the source Run and run list load, it is a loading dialog; afterwards it becomes the
    // form dialog.
    await screen.findByRole('button', { name: 'Remove coder' })
    const d = await dialog()
    expect(d.getByRole('status')).toHaveTextContent(
      trText('experiments.addRuns.copiedFrom', { run: 'coder @ aaaaaaa · glm-5.2' }) +
        ' coder @ aaaaaaa · glm-5.2',
    )
    expect(rowNames(d)).toEqual(['coder'])
    expect(d.getByLabelText('Repeats')).toHaveValue(2)
    expect(d.getByLabelText('Concurrent trials')).toHaveValue(2)
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    await waitFor(() => expect(submitted).toHaveLength(1))
    expect(submitted[0]).toMatchObject({
      agent_id: 'a2',
      commit_sha: 'a'.repeat(40),
      model: 'litellm/z-ai/glm-5.2',
      task_set_id: 'ts1',
      repeats: 2,
      n_concurrent_trials: 2,
      tags: ['sweep'],
    })
  })

  it('Duplicate 의 Repeats 는 원본 Run 에서 갈라 간 fork 실행을 세지 않는다', async () => {
    // A fork carries the original run's variant_id. The source Run has two repeats and one fork.
    extraRuns = [{ ...SOURCE, id: 'id-src-fork', run_id: 'src-fork', kind: 'fork' }]
    renderAddRuns(`/experiments/x1?add_runs=1&from=${SOURCE.id}`)

    await screen.findByRole('button', { name: 'Remove coder' })
    const d = await dialog()
    expect(d.getByLabelText('Repeats')).toHaveValue(2)
  })

  it('agent 상세에서 열면 그 agent 만 줄에 있다', async () => {
    renderAddRuns('/experiments/x1?add_runs=1&add_runs_agent=a2')

    const d = await dialog()
    await d.findByRole('button', { name: 'Remove coder' })
    expect(rowNames(d)).toEqual(['coder'])
  })

  it('Add agents 패널은 Apply 를 눌러야 반영하고, 새로 고른 것을 체크한 순서대로 아래에 붙인다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()
    await d.findByRole('button', { name: 'Remove mini' })

    // Checking and closing with Esc changes nothing.
    await user.click(d.getByRole('button', { name: 'Add agents' }))
    let panel = await screen.findByRole('dialog', { name: 'Add agents' })
    expect(within(panel).getByRole('option', { name: /mini/ })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    await user.click(within(panel).getByRole('option', { name: /planner/ }))
    expect(within(panel).getByText('2 selected')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Add agents' })).not.toBeInTheDocument(),
    )
    expect(rowNames(d)).toEqual(['mini'])

    // Checking planner then coder and applying appends them under mini in that order.
    await user.click(d.getByRole('button', { name: 'Add agents' }))
    panel = await screen.findByRole('dialog', { name: 'Add agents' })
    await user.click(within(panel).getByRole('option', { name: /planner/ }))
    await user.click(within(panel).getByRole('option', { name: /coder/ }))
    await user.click(within(panel).getByRole('button', { name: 'Apply' }))
    expect(rowNames(d)).toEqual(['mini', 'planner', 'coder'])

    // Enter in the filter also applies.
    await user.click(d.getByRole('button', { name: 'Add agents' }))
    panel = await screen.findByRole('dialog', { name: 'Add agents' })
    await user.click(within(panel).getByRole('option', { name: /mini/ }))
    await user.type(within(panel).getByPlaceholderText('Filter agents'), 'plan{Enter}')
    expect(rowNames(d)).toEqual(['planner', 'coder'])

    await user.click(d.getByRole('button', { name: 'Remove planner' }))
    expect(rowNames(d)).toEqual(['coder'])
  })

  it('Add models 패널은 짧은 이름과 provider, 가격을 provider 순, 이름순으로 보이고 필터에 맞는 것이 없으면 한 줄만 낸다', async () => {
    const openrouter = MODELS.openrouter
    MODELS.openrouter = [
      { id: 'upstage/solar-pro10', prompt_usd_per_million: 1, completion_usd_per_million: 1 },
      ...openrouter,
      { id: 'upstage/solar-pro9', prompt_usd_per_million: 1, completion_usd_per_million: 1 },
      { id: 'anthropic/claude-x', prompt_usd_per_million: 1, completion_usd_per_million: 1 },
    ]
    try {
      const user = userEvent.setup()
      renderAddRuns()
      const d = await dialog()
      await user.click(await d.findByRole('button', { name: 'Add models' }))
      const panel = within(await screen.findByRole('dialog', { name: 'Add models' }))
      await panel.findByRole('option', { name: /solar-pro10/ })

      // KEYS has openrouter before litellm, but the list is sorted by provider name.
      expect(panel.getAllByRole('option').map((o) => o.textContent?.split(' · ')[0])).toEqual([
        'glm-5.2litellm',
        'claude-xopenrouter',
        'gpt-oss-120bopenrouter',
        'solar-pro9openrouter',
        'solar-pro10openrouter',
      ])
      const glm = panel.getByRole('option', { name: /glm-5\.2/ })
      expect(glm).toHaveTextContent('litellm · $0.60 / $2.20 /1M')
      expect(glm).not.toHaveTextContent('z-ai/')
      await user.type(panel.getByPlaceholderText('Filter models'), 'zzz')
      expect(
        panel.getByText(tr('experiments.pickPanel.noMatch', { noun: 'models' })),
      ).toBeInTheDocument()
    } finally {
      MODELS.openrouter = openrouter
    }
  })

  it('Dialog 의 스크롤 잠금이 막은 휠은 패널 목록을 직접 움직인다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()
    await user.click(await d.findByRole('button', { name: 'Add models' }))
    const panel = within(await screen.findByRole('dialog', { name: 'Add models' }))
    const option = await panel.findByRole('option', { name: /glm-5\.2/ })
    const list = panel.getByRole('listbox')
    // jsdom always keeps scrollTop at 0, so only assignments are captured.
    let scrollTop = 0
    Object.defineProperty(list, 'scrollTop', {
      get: () => scrollTop,
      set: (value: number) => {
        scrollTop = value
      },
    })
    Object.defineProperty(list, 'clientHeight', { get: () => 200 })
    fireEvent.wheel(option, { deltaY: 120 })
    await waitFor(() => expect(scrollTop).toBe(120))
    fireEvent.wheel(option, { deltaY: -1, deltaMode: WheelEvent.DOM_DELTA_LINE })
    await waitFor(() => expect(scrollTop).toBe(88))
    fireEvent.wheel(option, { deltaY: 1, deltaMode: WheelEvent.DOM_DELTA_PAGE })
    await waitFor(() => expect(scrollTop).toBe(288))
    // The browser already scrolled for an unblocked wheel, so it moves no further.
    fireEvent.wheel(option, { deltaY: 120, cancelable: false })
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(scrollTop).toBe(288)
  })

  it('Add models 패널은 목록에 없는 모델을 key 를 등록한 provider 의 이름이면 버튼이나 Enter 로 직접 넣는다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()
    await user.click(await d.findByRole('button', { name: 'Add models' }))
    const panel = within(await screen.findByRole('dialog', { name: 'Add models' }))

    await user.type(panel.getByPlaceholderText('Filter models'), 'nokey/some-model')
    expect(panel.queryByRole('button', { name: /직접 넣기/ })).not.toBeInTheDocument()
    await user.clear(panel.getByPlaceholderText('Filter models'))
    await user.type(panel.getByPlaceholderText('Filter models'), 'litellm/new-model')
    await user.click(
      panel.getByRole('button', {
        name: tr('experiments.pickPanel.addTyped', { value: 'litellm/new-model' }),
      }),
    )
    await user.click(panel.getByRole('button', { name: 'Apply' }))
    expect((await d.findAllByText(/new-model/)).length).toBeGreaterThan(0)

    // Typing and pressing Enter adds and closes without pressing the button.
    await user.click(d.getByRole('button', { name: 'Add models' }))
    const again = within(await screen.findByRole('dialog', { name: 'Add models' }))
    await user.type(again.getByPlaceholderText('Filter models'), 'litellm/other-model{Enter}')
    expect(screen.queryByRole('dialog', { name: 'Add models' })).not.toBeInTheDocument()
    expect((await d.findAllByText(/other-model/)).length).toBeGreaterThan(0)
  })

  it('열면 첫 agent 의 version 칸에, version 직접 입력을 고르면 입력에 초점이 간다', async () => {
    const user = userEvent.setup()
    renderAddRuns('/experiments/x1')
    await user.click(await screen.findByRole('button', { name: 'Add runs' }))

    const d = await dialog()
    const first = await d.findByRole('combobox', { name: 'mini version' })
    await waitFor(() => expect(first).toHaveFocus())

    await user.click(first)
    await user.click(await screen.findByRole('option', { name: 'Enter version…' }))
    await waitFor(() =>
      expect(
        d.getByLabelText(tr('experiments.addRuns.typedLabel', { agent: 'mini' })),
      ).toHaveFocus(),
    )
  })

  it('판 목록에 Latest 가 없고 확인한 마지막 판에 (latest) 가 붙으며, 고른 판번호를 그대로 싣는다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()
    await user.click(await d.findByRole('combobox', { name: 'mini version' }))

    const options = screen.getAllByRole('option').map((o) => o.textContent)
    expect(options).toEqual(['2.5.0 (latest)', '2.4.6', 'Enter version…'])
    expect(options).not.toContain('Latest')
    await user.click(screen.getByRole('option', { name: '2.5.0 (latest)' }))
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    await waitFor(() => expect(submitted).toHaveLength(1))
    expect(submitted[0]).toMatchObject({
      agent_id: 'a1',
      agent_version: '2.5.0',
    })
  })

  it('이 실험에서 돌린 적 없는 agent 는 확인한 마지막 판이, 그 판이 없는 runtime 은 직접 입력이 기본이다', async () => {
    const user = userEvent.setup()
    extraAgents = [FRESH, PRIME]
    renderAddRuns()
    const d = await dialog()
    await pick(user, 'agents', [/fresh/, /prime/])

    expect(await d.findByRole('combobox', { name: 'fresh version' })).toHaveTextContent(
      '2.5.0 (latest)',
    )
    expect(d.getByRole('combobox', { name: 'mini version' })).toHaveTextContent('2.4.6')
    expect(d.getByRole('combobox', { name: 'prime version' })).toHaveTextContent('Enter version…')
    expect(d.queryByRole('button', { name: 'prime options' })).not.toBeInTheDocument()
    expect(await d.findByText(tr('experiments.addRuns.ruleTyped'))).toBeInTheDocument()
    expect(d.getByRole('button', { name: 'Start' })).toBeDisabled()
  })

  it('톱니 칸에서 고른 옵션만 싣고, 톱니에 바꾼 칸 수와 값 요약이 보인다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()
    await d.findByRole('button', { name: 'Remove mini' })

    const options = await openOptions(user, 'mini')
    expect(options.getByText('mini-swe-agent @ 2.4.6')).toBeInTheDocument()
    // Defaults set by the harbor adapter show, and options it does not set are Default.
    expect(options.getByLabelText('mini cost_limit')).toHaveAttribute('placeholder', 'Default (0)')
    expect(options.getByLabelText('mini max_turns')).toHaveAttribute('placeholder', 'Default')
    await user.click(options.getByRole('combobox', { name: 'mini reasoning_effort' }))
    await user.click(await screen.findByRole('option', { name: 'low' }))
    await user.type(options.getByLabelText('mini max_turns'), '0')

    const gear = d.getByRole('button', { name: 'mini options' })
    expect(gear).toHaveTextContent('2')
    expect(gear).toHaveAttribute('title', 'mini options: reasoning_effort=low, max_turns=0')
    expect(d.getByTitle('reasoning_effort=low, max_turns=0')).toBeInTheDocument()
    await user.click(options.getByRole('button', { name: 'Close options' }))
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    await waitFor(() => expect(submitted).toHaveLength(1))
    expect(submitted[0].agent_options).toEqual({ reasoning_effort: 'low', max_turns: 0 })
  })

  it('고른 판이 받는 옵션과 선택지만 그리고, 확인한 마지막 판보다 새 판은 확인한 판으로 거른다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()

    // 2.4.6 does not take reasoning_effort's xhigh (from 2.5.0).
    let options = await openOptions(user, 'mini')
    await user.click(options.getByRole('combobox', { name: 'mini reasoning_effort' }))
    expect(screen.queryByRole('option', { name: 'xhigh' })).not.toBeInTheDocument()
    await user.keyboard('{Escape}')
    await user.click(options.getByRole('button', { name: 'Close options' }))

    // 1.5.0 does not take reasoning_effort (from 2.0.0) at all.
    await user.click(d.getByRole('combobox', { name: 'mini version' }))
    await user.click(await screen.findByRole('option', { name: 'Enter version…' }))
    await user.type(
      d.getByLabelText(tr('experiments.addRuns.typedLabel', { agent: 'mini' })),
      '1.5.0',
    )
    options = await openOptions(user, 'mini')
    expect(options.queryByRole('combobox', { name: 'mini reasoning_effort' })).toBeNull()
    expect(options.getByLabelText('mini max_turns')).toBeInTheDocument()
    await user.click(options.getByRole('button', { name: 'Close options' }))

    // Versions newer than the last checked one (2.5.0) are filtered as the checked version, with a
    // note at the top of the field.
    await user.clear(d.getByLabelText(tr('experiments.addRuns.typedLabel', { agent: 'mini' })))
    await user.type(
      d.getByLabelText(tr('experiments.addRuns.typedLabel', { agent: 'mini' })),
      '2.6.0',
    )
    options = await openOptions(user, 'mini')
    expect(
      options.getByText(
        tr('experiments.agentOptionsPopover.unchecked', { unchecked: '2.6.0', checked: '2.5.0' }),
      ),
    ).toBeInTheDocument()
    await user.click(options.getByRole('combobox', { name: 'mini reasoning_effort' }))
    expect(await screen.findByRole('option', { name: 'xhigh' })).toBeInTheDocument()
  })

  it('숫자 칸에 맞지 않는 값은 그 칸 아래에 알리고 톱니를 빨갛게 하며 Start 를 끈다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()

    const options = await openOptions(user, 'mini')
    await user.type(options.getByLabelText('mini max_turns'), '2.5')
    await user.type(options.getByLabelText('mini cost_limit'), 'abc')

    expect(
      options.getByText(tr('experiments.agentOptionsPopover.enterInteger')),
    ).toBeInTheDocument()
    expect(options.getByText(tr('experiments.agentOptionsPopover.enterNumber'))).toBeInTheDocument()
    expect(options.getByLabelText('mini max_turns')).toHaveAttribute('aria-invalid', 'true')
    const gear = d.getByRole('button', { name: 'mini options' })
    expect(gear).toHaveClass('bg-crit')
    // The background stays red even while the field is open; the open state's default background
    // would hide the white gear.
    expect(gear).toHaveAttribute('aria-expanded', 'true')
    expect(gear).toHaveClass('aria-expanded:bg-crit')
    expect(gear).not.toHaveClass('aria-expanded:bg-secondary')
    expect(gear.textContent).toBe('')
    expect(
      d.getByText(tr('experiments.addRuns.ruleOptionsBad', { agent: 'mini' })),
    ).toBeInTheDocument()
    expect(d.getByRole('button', { name: 'Start' })).toBeDisabled()
  })

  it('숫자로 받는 글자 칸은 서버와 같은 모양만 받는다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    await dialog()

    const options = await openOptions(user, 'mini')
    await user.type(options.getByLabelText('mini cost_limit'), '1e5')

    expect(options.getByText(tr('experiments.agentOptionsPopover.enterNumber'))).toBeInTheDocument()
  })

  it('판번호를 직접 적고 칸을 떠나면 그 판이 받지 않는 값만 빼고 Toast 로 알린다', async () => {
    const user = userEvent.setup()
    renderAddRuns()
    const d = await dialog()

    await user.click(await d.findByRole('combobox', { name: 'mini version' }))
    await user.click(await screen.findByRole('option', { name: '2.5.0 (latest)' }))
    const options = await openOptions(user, 'mini')
    await user.click(options.getByRole('combobox', { name: 'mini reasoning_effort' }))
    await user.click(await screen.findByRole('option', { name: 'xhigh' }))
    await user.type(options.getByLabelText('mini max_turns'), '7')
    await user.click(options.getByRole('button', { name: 'Close options' }))

    await user.click(d.getByRole('combobox', { name: 'mini version' }))
    await user.click(await screen.findByRole('option', { name: 'Enter version…' }))
    await user.type(
      d.getByLabelText(tr('experiments.addRuns.typedLabel', { agent: 'mini' })),
      '2.4.1',
    )
    expect(
      screen.queryByText(/mini 의 version 2.4.1 에서 쓸 수 없는 옵션 값을 뺐습니다/),
    ).not.toBeInTheDocument()
    await user.tab()

    expect(
      await screen.findByText(
        tr('experiments.agentOptionsPopover.droppedToast', {
          agent: 'mini',
          version: '2.4.1',
          values: 'reasoning_effort=xhigh',
        }),
      ),
    ).toBeInTheDocument()
    expect(d.getByRole('button', { name: 'mini options' })).toHaveAttribute(
      'title',
      'mini options: max_turns=7',
    )
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(submitted).toHaveLength(1))
    expect(submitted[0].agent_options).toEqual({ max_turns: 7 })
  })

  it('옵션 없이 Start 하면 제출에 agent_options 가 없다', async () => {
    const user = userEvent.setup()
    renderAddRuns()

    const d = await dialog()
    await d.findByRole('button', { name: 'Remove mini' })
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))

    await waitFor(() => expect(submitted).toHaveLength(1))
    expect(submitted[0]).not.toHaveProperty('agent_options')
  })

  it('Duplicate 원본의 값을 지금 판이 받지 않으면 빼고 Toast 로 알린다', async () => {
    const user = userEvent.setup()
    renderAddRuns(`/experiments/x1?add_runs=1&from=${MINI_OLD_SOURCE.id}`)

    expect(
      await screen.findByText(
        tr('experiments.agentOptionsPopover.droppedToast', {
          agent: 'mini',
          version: '1.5.0',
          values: 'reasoning_effort=low',
        }),
      ),
    ).toBeInTheDocument()
    const d = await dialog()
    expect(d.getByRole('button', { name: 'mini options' })).toHaveAttribute(
      'title',
      'mini options: max_turns=0',
    )
    await waitFor(() => expect(d.getByRole('button', { name: 'Start' })).toBeEnabled())
    await user.click(d.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(submitted).toHaveLength(1))
    expect(submitted[0]).toMatchObject({ agent_version: '1.5.0', agent_options: { max_turns: 0 } })
  })

  it('LiteLLM 이 고른 모델에서 빼는 값이면 칸 아래와 요약 상자에 경고하고 Start 는 막지 않는다', async () => {
    const user = userEvent.setup()
    extraAgents = [TERMINUS]
    optionDrops = {
      'openrouter/openai/gpt-oss-120b': [],
      'litellm/z-ai/glm-5.2': ['reasoning_effort'],
    }
    renderAddRuns('/experiments/x1?add_runs=1&add_runs_agent=a6')
    const d = await dialog()
    await d.findByRole('button', { name: 'Remove term' })
    await pick(user, 'models', [/glm-5\.2/])

    const options = await openOptions(user, 'term')
    await user.click(options.getByRole('combobox', { name: 'term reasoning_effort' }))
    await chooseAndSettle(user, 'high')

    expect(
      await options.findByText(
        tr('experiments.agentOptionsPopover.litellmDrops', { models: 'glm-5.2' }),
      ),
    ).toBeInTheDocument()
    expect(
      d.getByText(
        tr('experiments.addRuns.litellmDrop', { names: 'glm-5.2', key: 'reasoning_effort' }),
      ),
    ).toBeInTheDocument()
    expect(optionDropBodies.at(-1)).toEqual({
      models: ['openrouter/openai/gpt-oss-120b', 'litellm/z-ai/glm-5.2'],
      agent_options: { reasoning_effort: 'high' },
    })
    expect(d.getByRole('button', { name: 'Start' })).toBeEnabled()
  })

  it('LiteLLM 계산이 실패하면 경고 없이 둔다', async () => {
    const user = userEvent.setup()
    extraAgents = [TERMINUS]
    optionDrops = null
    renderAddRuns('/experiments/x1?add_runs=1&add_runs_agent=a6', createTestQueryClient())
    const d = await dialog()
    await d.findByRole('button', { name: 'Remove term' })

    const options = await openOptions(user, 'term')
    await user.click(options.getByRole('combobox', { name: 'term reasoning_effort' }))
    await chooseAndSettle(user, 'high')

    await waitFor(() => expect(optionDropBodies).toHaveLength(1))
    expect(
      options.queryByText(
        trPattern('experiments.agentOptionsPopover.litellmDrops', { models: /.*/ }),
      ),
    ).toBeNull()
    expect(d.getByRole('button', { name: 'Start' })).toBeEnabled()
  })

  it('Datasets 의 Use in New Experiment 로 열면 고른 taskset 이 Run 이 없어도 미리 골라져 있다', async () => {
    extraSets = [
      { ...TASK_SET, id: 'ts2', name: 'tb2-new', locked: false },
      { ...TASK_SET, id: 'ts3', name: 'tb2-hidden', published: false },
    ]
    const user = userEvent.setup()
    renderAddRuns('/experiments/x1?add_runs=1&add_runs_taskset=ts2')

    const d = await dialog()
    await waitFor(() =>
      expect(d.getByRole('combobox', { name: 'Taskset' })).toHaveTextContent('tb2-new'),
    )
    await user.click(d.getByRole('combobox', { name: 'Taskset' }))
    expect(screen.queryByRole('option', { name: 'tb2-hidden' })).not.toBeInTheDocument()
  })

  it('이전 커밋이 없는 브랜치에서 Older commits… 를 고르면 그 사유로 Start 가 꺼진다', async () => {
    const user = userEvent.setup()
    renderAddRuns('/experiments/x1?add_runs=1&add_runs_agent=a2')

    const d = await dialog()
    await user.click(await d.findByRole('combobox', { name: 'coder version' }))
    await user.click(await screen.findByRole('option', { name: 'Older commits…' }))

    expect(
      await d.findByText(tr('experiments.addRuns.ruleNoOlder', { agent: 'coder' })),
    ).toBeInTheDocument()
    expect(d.getByRole('button', { name: 'Start' })).toBeDisabled()
  })

  it('Add runs 를 열고 닫아도 History 의 agent 인자는 남는다', async () => {
    const user = userEvent.setup()
    function Search() {
      return <output aria-label="search">{useLocation().search}</output>
    }
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={['/experiments/x1?agent=a1']}>
          <Routes>
            <Route
              path="/experiments/:experimentId"
              element={
                <>
                  <ExperimentPage />
                  <Search />
                </>
              }
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )

    await user.click(await screen.findByRole('button', { name: 'Add runs' }))
    expect(screen.getByLabelText('search')).toHaveTextContent('?agent=a1&add_runs=1')
    const d = await dialog()
    await user.click(d.getByRole('button', { name: 'Cancel' }))

    await waitFor(() => expect(screen.getByLabelText('search')).toHaveTextContent(/^\?agent=a1$/))
  })
})
