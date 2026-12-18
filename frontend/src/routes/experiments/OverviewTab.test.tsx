import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Agent } from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import type { RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { OverviewTab } from '@/routes/experiments/OverviewTab'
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

function makeAgent(id: string, name: string, created: string): Agent {
  return {
    id,
    experiment_id: 'x1',
    name,
    runtime: 'mini-swe-agent',
    repo: '',
    branch: '',
    package_dir: '',
    entry_file: '',
    description: '',
    labels: [],
    creator: 'Someone',
    creator_email: 'someone@example.com',
    run_count: 0,
    created_at: created,
    archived_at: null,
  } as Agent
}

const ALPHA = makeAgent('g1', 'alpha', '2026-11-01T00:00:00')
const BETA = makeAgent('g2', 'beta', '2026-11-01T01:00:00')

function repeat(
  id: string,
  agent: Agent,
  variant: string,
  started: string,
  overrides: Partial<RunSummary> = {},
) {
  return makeRun({
    run_id: id,
    experiment_id: 'x1',
    variant_id: variant,
    agent_id: agent.id,
    agent_name: agent.name,
    task_set_id: 'ts-easy',
    started_at: started,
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

let runs: RunSummary[] = []
let agents: Agent[] = []

beforeEach(() => {
  runs = []
  agents = [ALPHA, BETA]
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = new URL(request.url)
      if (url.pathname === '/api/auth/me') return json(SIGNED_IN_ME)
      if (url.pathname === '/api/runs') return json(runs)
      if (url.pathname === '/api/runtimes') return json([])
      if (url.pathname === '/api/task-sets') return json([])
      if (url.pathname === '/api/datasets') return json([])
      if (url.pathname === '/api/experiments/x1/agents') {
        return json(url.searchParams.get('archived') === 'true' ? [] : agents)
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${request.url}`)
    }),
  )
})

function renderTab() {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={['/experiments/x1']}>
        <OverviewTab experiment={EXPERIMENT} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

/** Row headers of Best by agent; the title carries rank, name and extra info together. */
async function boardRows() {
  await screen.findByText('Best by agent')
  return screen.getAllByTitle(/^\d+\. /).map((row) => row.getAttribute('title'))
}

function runsTable() {
  return screen.getAllByRole('table').at(-1)!
}

describe('OverviewTab', () => {
  it('연속 점수 Run 은 Best by agent 와 Runs 표의 Score 를 데이터셋 단위로 적고 막대를 세 단계 색으로 칠한다', async () => {
    const continuous = {
      mean_scored: true,
      scoring: REVIEWBENCH,
      resolved: 0,
      done: 10,
      task_count: 10,
    }
    runs = [
      repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00', { ...continuous, reward_sum: 2.98 }),
      repeat('b1', BETA, 'vb', '2026-11-02T02:00:00', { ...continuous, reward_sum: 8.1 }),
    ]
    renderTab()

    await boardRows()
    expect(screen.getAllByText('81.0').length).toBeGreaterThan(0)
    const table = runsTable()
    const low = within(table).getByRole('row', { name: /29\.8/ })
    expect(low).not.toHaveTextContent('%')
    // 29.8 is within 30% of the range (0 to 100), so it is red.
    expect(low.querySelector('.bg-crit')).not.toBeNull()
  })

  describe('Best by agent', () => {
    it('agent 마다 평균이 가장 높은 Run 을 골라 높은 순으로 세운다', async () => {
      runs = [
        repeat('a1', ALPHA, 'va-low', '2026-11-02T01:00:00', { resolved: 4 }),
        repeat('a2', ALPHA, 'va-high', '2026-11-02T02:00:00', { resolved: 9 }),
        repeat('b1', BETA, 'vb', '2026-11-02T03:00:00', { resolved: 6 }),
      ]
      renderTab()

      const rows = await boardRows()
      expect(rows).toHaveLength(2)
      expect(rows[0]).toMatch(/^1\. alpha .*2 runs/)
      expect(rows[1]).toMatch(/^2\. beta /)
    })

    it('카드가 좁아지면 Taskset 고르기 칸이 카드 밖으로 넘치지 않고 줄어든다', async () => {
      runs = [repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00')]
      renderTab()
      await boardRows()

      // 카드 최소폭(320px)이 Taskset 글자와 280px 칸을 합친 폭보다 좁아 라벨이 줄어들 수 있어야 한다.
      // 칸(SelectTrigger)은 원래 min-w-0 이라 라벨만 줄어들면 칸도 함께 줄어든다.
      const trigger = screen.getByRole('combobox', { name: 'Taskset' })
      expect(trigger.closest('label')).toHaveClass('min-w-0')
      expect(trigger).toHaveClass('min-w-0')
    })

    it('고른 taskset 의 Run 만 견준다', async () => {
      runs = [
        repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00', { resolved: 9 }),
        repeat('a2', ALPHA, 'va', '2026-11-02T02:00:00', { resolved: 9 }),
        repeat('b1', BETA, 'vb', '2026-11-02T03:00:00', { task_set_id: 'ts-hard' }),
      ]
      renderTab()

      expect(await boardRows()).toEqual([expect.stringMatching(/^1\. alpha /)])

      await userEvent.click(screen.getByRole('combobox', { name: 'Taskset' }))
      await userEvent.click(screen.getByRole('option', { name: 'ts-hard' }))
      expect(await boardRows()).toEqual([expect.stringMatching(/^1\. beta /)])
    })

    it('로그인한 사람이 등록한 agent 행을 강조하고 보조 줄 끝에 내 agent 를 붙인다', async () => {
      const mine = { ...BETA, creator: SIGNED_IN_ME.name, creator_email: SIGNED_IN_ME.email }
      agents = [ALPHA, mine]
      runs = [
        repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00', { resolved: 9 }),
        repeat('b1', mine, 'vb', '2026-11-02T02:00:00', { resolved: 6 }),
      ]
      renderTab()

      expect(await boardRows()).toEqual([
        expect.not.stringMatching(/내 Agent/),
        expect.stringMatching(/^2\. beta .* · 내 Agent$/),
      ])
      expect(screen.getByTitle(/^2\. beta /)).toHaveClass('font-semibold')
      expect(screen.getByTitle(/^1\. alpha /)).not.toHaveClass('font-semibold')
    })

    it('다른 사람이 등록한 agent 와 등록자 기록이 없는 agent 에는 내 agent 가 붙지 않는다', async () => {
      const namesake = { ...ALPHA, creator: SIGNED_IN_ME.name, creator_email: 'other@example.com' }
      const unrecorded = { ...BETA, creator: SIGNED_IN_ME.name, creator_email: null }
      const mine = {
        ...makeAgent('m1', 'mine', '2026-11-01T02:00:00'),
        creator_email: SIGNED_IN_ME.email,
      }
      agents = [namesake, unrecorded, mine]
      runs = [
        repeat('a1', namesake, 'va', '2026-11-02T01:00:00', { resolved: 9 }),
        repeat('b1', unrecorded, 'vb', '2026-11-02T02:00:00', { resolved: 6 }),
        repeat('m1', mine, 'vm', '2026-11-02T03:00:00', { resolved: 3 }),
      ]
      renderTab()

      expect(await boardRows()).toEqual([
        expect.not.stringMatching(/내 Agent/),
        expect.not.stringMatching(/내 Agent/),
        expect.stringMatching(/^3\. mine .*내 Agent$/),
      ])
    })

    it('모두 보기를 접어도 상위 10위 밖의 내 agent 행은 남는다', async () => {
      const others = Array.from({ length: 11 }, (_, i) =>
        makeAgent(`o${i}`, `other-${i}`, `2026-11-01T00:${String(i).padStart(2, '0')}:00`),
      )
      const mine = {
        ...makeAgent('m1', 'mine', '2026-11-01T01:00:00'),
        creator_email: SIGNED_IN_ME.email,
      }
      agents = [...others, mine]
      runs = [
        ...others.map((agent, i) =>
          repeat(`r${i}`, agent, `v${i}`, '2026-11-02T01:00:00', { resolved: 9 }),
        ),
        repeat('rm', mine, 'vm', '2026-11-02T02:00:00', { resolved: 1 }),
      ]
      renderTab()

      const rows = await boardRows()
      expect(
        screen.getByRole('button', { name: tr('experiments.overviewTab.showAll', { total: 12 }) }),
      ).toBeInTheDocument()
      expect(rows).toHaveLength(11)
      expect(rows.at(-1)).toMatch(/^12\. mine .*내 Agent$/)
    })
  })

  describe('Runs 표', () => {
    it('Group by condition 은 조건 하나를 한 줄로 묶어 평균과 반복 수를 적는다', async () => {
      runs = [
        repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00', { resolved: 6 }),
        repeat('a2', ALPHA, 'va', '2026-11-02T02:00:00', { resolved: 8 }),
      ]
      renderTab()
      await screen.findByText('Best by agent')

      await userEvent.click(screen.getByRole('switch', { name: 'Group by condition' }))
      const rows = within(runsTable()).getAllByRole('row').slice(1)
      expect(rows).toHaveLength(1)
      expect(within(rows[0]).getAllByRole('cell')[2]).toHaveTextContent('2')
      expect(within(rows[0]).getAllByRole('cell')[3]).toHaveTextContent('70% ± 14.1')
    })

    it('Success 는 queued 가 아닌 반복이면 끝나지 않았어도 푼 수 / 예정 수를 보인다', async () => {
      runs = [
        repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00', {
          status: 'running',
          resolved: 3,
          done: 4,
          task_count: 10,
        }),
        repeat('a2', ALPHA, 'vb', '2026-11-02T02:00:00', {
          status: 'stopped',
          resolved: 2,
          done: 5,
          task_count: 10,
        }),
        repeat('a3', ALPHA, 'vc', '2026-11-02T03:00:00', {
          status: 'queued',
          resolved: 0,
          done: 0,
          task_count: 10,
        }),
      ]
      renderTab()
      await screen.findByText('Best by agent')

      const table = runsTable()
      const column = within(table)
        .getAllByRole('columnheader')
        .findIndex((head) => head.textContent === 'Success')
      const cellOf = (row: HTMLElement) => within(row).getAllByRole('cell')[column]
      const rows = within(table).getAllByRole('row').slice(1)
      const byStatus = (status: string) =>
        rows.find((row) => within(row).queryByText(status, { exact: true }))!
      expect(cellOf(byStatus('running'))).toHaveTextContent('30%')
      expect(cellOf(byStatus('stopped'))).toHaveTextContent('20%')
      expect(cellOf(byStatus('queued'))).toHaveTextContent('–')
    })

    it('필터 칩은 sm 크기다', async () => {
      runs = [repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00')]
      renderTab()
      await screen.findByText('Best by agent')

      const chip = screen.getByRole('button', { name: /^Status/ }).closest('[data-slot="filter"]')
      expect(chip).toHaveAttribute('data-size', 'sm')
    })

    it('묶음 안내 문구가 행을 눌렀을 때 열리는 것까지 적는다', async () => {
      runs = [repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00')]
      renderTab()
      await screen.findByText('Best by agent')

      await userEvent.click(screen.getByRole('switch', { name: 'Group by condition' }))
      expect(screen.getByText(tr('experiments.overviewTab.groupedNote'))).toBeInTheDocument()
    })

    it('긴 manual taskset 라벨은 줄여 그리고 전체는 title 에 둔다', async () => {
      const digest = `terminal-bench/terminal-bench-2-1:sha256:${'7d'.repeat(32)}`
      runs = [
        repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00', {
          task_set_id: null,
          benchmark: digest,
        }),
      ]
      renderTab()
      await screen.findByText('Best by agent')

      const tag = within(runsTable())
        .getAllByText(/\(manual\)/)
        .at(0)!
        .closest('[data-slot="tag"]')!
      // max-w-full does not apply in table cells without a set width, so a fixed cap is used. The
      // Run cell is fixed at 300px, so it is lower than TasksetTag's default cap to fit 1440 wide.
      expect(tag).toHaveClass('max-w-[240px]')
      expect(tag).toHaveAttribute('title', expect.stringContaining(digest))
      expect(tag.firstElementChild).toHaveClass('truncate')
    })

    it('Group by condition 의 Status 거르기는 첫 반복이 아닌 반복의 상태도 본다', async () => {
      runs = [
        repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00'),
        repeat('a2', ALPHA, 'va', '2026-11-02T02:00:00', { status: 'failed' }),
      ]
      renderTab()
      await screen.findByText('Best by agent')

      await userEvent.click(screen.getByRole('switch', { name: 'Group by condition' }))
      await userEvent.click(screen.getByRole('button', { name: /^Status/ }))
      await userEvent.click(screen.getByRole('option', { name: 'failed' }))
      await userEvent.keyboard('{Escape}')

      const rows = within(runsTable()).getAllByRole('row').slice(1)
      expect(rows).toHaveLength(1)
      expect(rows[0]).not.toHaveTextContent(tr('experiments.overviewTab.noRunsShown'))
    })

    it('Hide failed 는 실패한 반복을 숨기고 숨긴 수를 적는다', async () => {
      runs = [
        repeat('a1', ALPHA, 'va', '2026-11-02T01:00:00'),
        repeat('a2', ALPHA, 'va', '2026-11-02T02:00:00', { status: 'failed' }),
        repeat('b1', BETA, 'vb', '2026-11-02T03:00:00', { status: 'failed' }),
      ]
      renderTab()
      await screen.findByText('Best by agent')
      expect(within(runsTable()).getAllByRole('row').slice(1)).toHaveLength(3)

      await userEvent.click(screen.getByRole('switch', { name: 'Hide failed' }))
      expect(within(runsTable()).getAllByRole('row').slice(1)).toHaveLength(1)
      expect(screen.getByRole('switch', { name: 'Hide failed (2)' })).toBeChecked()
    })
  })
})
