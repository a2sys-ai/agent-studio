import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Agent } from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import type { RunDetail, RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { HistoryTab } from '@/routes/experiments/HistoryTab'
import { makeRun } from '@/test/runs'
import { SIGNED_IN_ME } from '@/test/setup'
import { REVIEWBENCH } from '@/test/scoring'
import { tr } from '@/test/tr'

const EXPERIMENT: Experiment = {
  id: 'x1',
  name: 'evolve30',
  description: '',
  owner: 'owner@example.com',
  owner_email: 'owner@example.com',
  visibility: 'public',
  editors: [],
  can: ['view', 'run', 'edit', 'delete_run', 'delete', 'manage_access', 'transfer'],
  notify: true,
  slack_channel: null,
  created_at: '2026-11-01T00:00:00',
}

function makeAgent(overrides: Partial<Agent> & { id: string; name: string }): Agent {
  return {
    experiment_id: 'x1',
    runtime: 'deepseek-harness',
    repo: 'example/agent-a',
    branch: 'main',
    package_dir: '',
    entry_file: '',
    description: '',
    labels: [],
    creator: 'owner@example.com',
    run_count: 0,
    created_at: '2026-11-01T00:00:00',
    ...overrides,
  }
}

const SHA_A = 'aaaaaaa1111111111111111111111111111111111'
const SHA_B = 'bbbbbbb2222222222222222222222222222222222'

const NO_REPO = makeAgent({ id: 'g0', name: 'solo-runner', repo: '', runtime: 'mini-swe-agent' })
const WITH_REPO = makeAgent({ id: 'g1', name: 'coder' })

function repeat(
  id: string,
  variant: string,
  sha: string,
  started: string,
  overrides: Partial<RunDetail> = {},
) {
  return makeRun({
    run_id: id,
    experiment_id: 'x1',
    variant_id: variant,
    agent_id: 'g1',
    agent_name: 'coder',
    agent_git_sha: sha,
    model: 'openrouter/upstage/solar-pro4',
    done: 10,
    resolved: 6,
    task_count: 10,
    cost_usd: 0.5,
    started_at: started,
    finished_at: started,
    created_at: started,
    ...overrides,
  })
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

let agents: Agent[] = []
let archivedAgents: Agent[] = []
let runs: RunSummary[] = []

const RUNTIMES = [
  {
    name: 'deepseek-harness',
    requires_repo: true,
    takes_version: true,
    takes_log_level: false,
    options: [],
  },
]

beforeEach(() => {
  agents = [NO_REPO, WITH_REPO]
  archivedAgents = []
  runs = [
    repeat('a1', 'v1', SHA_A, '2026-11-02T01:00:00'),
    repeat('a2', 'v1', SHA_A, '2026-11-02T02:00:00', { resolved: 8 }),
    repeat('b1', 'v2', SHA_B, '2026-11-03T01:00:00', { resolved: 9 }),
  ]
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = new URL(request.url)
      if (url.pathname === '/api/auth/me') return json(SIGNED_IN_ME)
      if (url.pathname === '/api/task-sets') return json([])
      if (url.pathname === '/api/datasets') return json([])
      if (url.pathname === '/api/runs') return json(runs)
      if (url.pathname === '/api/experiments/x1/agents') {
        return json(url.searchParams.get('archived') === 'true' ? archivedAgents : agents)
      }
      if (url.pathname === '/api/runtimes') return json(RUNTIMES)
      const detail = url.pathname.match(/^\/api\/runs\/(.+)$/)?.[1]
      if (detail && detail !== 'batch') return json(runs.find((run) => run.id === detail) ?? null)
      if (url.pathname === '/api/experiments/x1/agents/g1/commits') {
        return json([
          { sha: SHA_A, message: 'first prompt', committed_at: '2026-11-02T00:00:00' },
          { sha: SHA_B, message: 'tighten tools', committed_at: '2026-11-03T00:00:00' },
        ])
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${request.url}`)
    }),
  )
})

function renderTab(path = '/experiments/x1') {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <HistoryTab experiment={EXPERIMENT} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('HistoryTab', () => {
  it('연속 점수 taskset 은 커밋 표와 축을 데이터셋 단위로 적는다', async () => {
    const continuous = { mean_scored: true, scoring: REVIEWBENCH, resolved: 0 }
    runs = [
      repeat('a1', 'v1', SHA_A, '2026-11-02T01:00:00', { ...continuous, reward_sum: 4.5 }),
      repeat('b1', 'v2', SHA_B, '2026-11-03T01:00:00', { ...continuous, reward_sum: 6.2 }),
    ]
    renderTab()
    await screen.findByText('tighten tools')

    const rows = screen.getAllByRole('row')
    expect(rows[1]).toHaveTextContent('62.0')
    expect(rows[2]).toHaveTextContent('45.0')
    expect(rows[1]).not.toHaveTextContent('%')
    const axis = screen.getByRole('img', { name: tr('experiments.historyTab.chartLabel') })
    expect(axis.textContent).not.toContain('%')
  })

  it('등록된 agent 가 없으면 안내를 낸다', async () => {
    agents = []
    renderTab()
    expect(await screen.findByText(tr('experiments.historyTab.noAgents'))).toBeInTheDocument()
  })

  it('repo 가 있는 첫 agent 를 기본으로 고른다', async () => {
    renderTab()
    expect(await screen.findByText('Commits')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Agent' })).toHaveTextContent('coder')
  })

  it('URL 의 agent 가 repo 없는 agent 면 커밋 축 없음 안내를 낸다', async () => {
    renderTab('/experiments/x1?agent=g0')
    expect(await screen.findByText(tr('experiments.historyTab.noCommitsTitle'))).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Agent' })).toHaveTextContent(
      tr('experiments.historyTab.agentNoCommits', { name: 'solo-runner' }),
    )
    expect(screen.queryByText('Commits')).not.toBeInTheDocument()
  })

  it('끝났고 채점이 하나라도 있는 반복만 센다', async () => {
    runs.push(
      repeat('f1', 'v1', SHA_A, '2026-11-02T03:00:00', { status: 'failed' }),
      repeat('z1', 'v1', SHA_A, '2026-11-02T04:00:00', { done: 0, resolved: 0 }),
      repeat('r1', 'v1', SHA_A, '2026-11-02T05:00:00', { status: 'running' }),
      repeat('o1', 'v9', 'ccccccc', '2026-11-04T00:00:00', { experiment_id: 'other' }),
    )
    renderTab()
    const row = (await screen.findByText('first prompt')).closest('tr')!
    // Commit A has two repeats, a1 and a2.
    expect(within(row).getByText('+1 more', { exact: false })).toBeInTheDocument()
    expect(within(row).getAllByRole('cell')[2]).toHaveTextContent('2')
    expect(screen.getByText('2개 · 최근 실행 순')).toBeInTheDocument()
  })

  it('채점이 끝난 실행이 없으면 빈 상태를 낸다', async () => {
    runs = [repeat('f1', 'v1', SHA_A, '2026-11-02T03:00:00', { status: 'failed' })]
    renderTab()
    expect(await screen.findByText(tr('experiments.historyTab.noRunsTitle'))).toBeInTheDocument()
  })

  it('커밋 표는 마지막 실행 순이고 model 열에 평균과 표본을 적는다', async () => {
    renderTab()
    await screen.findByText('tighten tools')
    const rows = screen.getAllByRole('row')
    expect(screen.getAllByRole('columnheader').map((header) => header.textContent)).toEqual([
      'Commit',
      'Last run',
      'Runs',
      'solar-pro4',
    ])
    // The first row after the header is commit B, which ran last.
    expect(rows[1]).toHaveTextContent('bbbbbbb')
    expect(rows[1]).toHaveTextContent('tighten tools')
    expect(rows[1]).toHaveTextContent('90%')
    expect(rows[2]).toHaveTextContent('aaaaaaa')
    expect(rows[2]).toHaveTextContent('70% ± 14.1 · 2')
    expect(within(rows[2]).getByRole('link')).toHaveAttribute(
      'href',
      `https://github.com/example/agent-a/commit/${SHA_A}`,
    )
    expect(within(rows[2]).getByRole('link')).toHaveAttribute('target', '_blank')
  })

  it('행을 펼치면 그 커밋의 반복이 보인다', async () => {
    renderTab()
    const row = (await screen.findByText('first prompt')).closest('tr')!
    await userEvent.click(
      within(row).getByRole('button', { name: tr('experiments.historyTab.expand') }),
    )
    expect(screen.getByRole('columnheader', { name: 'Duration' })).toBeInTheDocument()
    expect(screen.getByText('6/10')).toBeInTheDocument()
    expect(screen.getByText('8/10')).toBeInTheDocument()
  })

  it('긴 taskset 라벨은 차트 머리에서 줄여 그리고 전체는 title 에 둔다', async () => {
    const long = `terminal-bench/x:sha256:${'7d'.repeat(32)}`
    runs = [
      repeat('a1', 'v1', SHA_A, '2026-11-02T01:00:00', { task_set_id: null, benchmark: long }),
    ]
    renderTab()
    await screen.findByText('Commits')

    const head = screen.getByTitle(new RegExp(`^coder · ${long}`))
    expect(head).toHaveClass('truncate')
  })

  it('차트 오른쪽 여백이 짧은 model 의 끝 라벨 증감까지 담는다', async () => {
    runs = [
      repeat('a1', 'v1', SHA_A, '2026-11-02T01:00:00', { model: 'p/b' }),
      repeat('b1', 'v2', SHA_B, '2026-11-03T01:00:00', { model: 'p/b', resolved: 9 }),
    ]
    renderTab()
    await screen.findByText('Commits')
    // The label starts 10 from the end point, and the delta text (+20.0%p) is about 44 wide.
    const x2 = Number(document.querySelector('svg line.stroke-border')!.getAttribute('x2'))
    expect(900 - x2).toBeGreaterThanOrEqual(10 + 44)
  })

  it('model 이 둘 이상일 때만 Model select 와 범례를 낸다', async () => {
    renderTab()
    await screen.findByText('Commits')
    expect(screen.queryByRole('combobox', { name: 'Model' })).not.toBeInTheDocument()
    expect(screen.queryByText('openrouter', { exact: false })).not.toBeInTheDocument()
  })

  describe('model 이 색보다 많을 때', () => {
    const MODELS = ['p/m-a', 'p/m-b', 'p/m-c', 'p/m-d', 'p/m-e', 'p/m-f']

    function sixModels(failed: string[] = []) {
      runs = MODELS.map((model, i) =>
        repeat(`s${i}`, `v${i}`, SHA_A, `2026-11-02T0${i}:00:00`, {
          model,
          ...(failed.includes(model) ? { status: 'failed' as const } : {}),
        }),
      )
    }

    function headerDot(name: string) {
      const header = screen.getByRole('columnheader', { name })
      return header.querySelector<HTMLElement>('[aria-hidden="true"]')?.style.background ?? null
    }

    it('선을 그리지 않는 model 의 머리에는 색 점을 찍지 않는다', async () => {
      sixModels()
      renderTab()
      await screen.findByText('Commits')
      expect(headerDot('m-a')).toBe('var(--chart-1)')
      expect(headerDot('m-f')).toBeNull()
    })

    it('선을 그리지 않는 model 의 반복 점은 선 색 대신 흐린 색이다', async () => {
      sixModels()
      renderTab()
      const point = await screen.findByRole('link', { name: /m-f #1/ })
      expect(point.querySelector('circle')).toHaveAttribute('fill', 'var(--subtle)')
      const drawnPoint = screen.getByRole('link', { name: /m-a #1/ })
      expect(drawnPoint.querySelector('circle')).toHaveAttribute('fill', 'var(--chart-1)')
    })

    it('제 색이 이미 쓰인 model 은 남은 색을 받아 선끼리 겹치지 않는다', async () => {
      // m-b has no finished run, so there are five lines: a, c, d, e, f. f's own color is the
      // first color, same as a.
      sixModels(['p/m-b'])
      renderTab()
      await screen.findByText('Commits')
      const dots = ['m-a', 'm-c', 'm-d', 'm-e', 'm-f'].map(headerDot)
      expect(dots).toEqual([
        'var(--chart-1)',
        'var(--chart-3)',
        'var(--chart-4)',
        'var(--chart-5)',
        'var(--chart-2)',
      ])
    })

    it('차트의 다섯 선이 서로 다른 색이고 표 머리 점과 같다', async () => {
      // Lines need at least two points, so there are repeats on two commits.
      sixModels(['p/m-b'])
      runs.push(
        ...MODELS.filter((model) => model !== 'p/m-b').map((model, i) =>
          repeat(`t${i}`, `w${i}`, SHA_B, `2026-11-03T0${i}:00:00`, { model }),
        ),
      )
      renderTab()
      await screen.findByText('Commits')
      const strokes = [...document.querySelectorAll('polyline')].map((line) =>
        line.getAttribute('stroke'),
      )
      expect(strokes).toHaveLength(5)
      expect(new Set(strokes).size).toBe(5)
      expect(new Set(strokes)).toEqual(new Set(['m-a', 'm-c', 'm-d', 'm-e', 'm-f'].map(headerDot)))
    })
  })

  it('model 이 둘이면 Model select 가 나온다', async () => {
    runs.push(repeat('m1', 'v3', SHA_A, '2026-11-02T06:00:00', { model: 'openrouter/lg/exaone' }))
    renderTab()
    await screen.findByText('Commits')
    expect(screen.getByRole('combobox', { name: 'Model' })).toHaveTextContent('All models (2)')
  })
})
