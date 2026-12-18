import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import type { Rollout } from '@/api/queries/rollouts'
import type { ProblemResult } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { ForkPanel } from '@/routes/fork/ForkPanel'
import { createTestQueryClient } from '@/test/queryClient'
import { ACCURACY, ALGOTUNE } from '@/test/scoring'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trPattern } from '@/test/tr'

const RUN = 'run-1'
const TRIAL = 'fix-git__abc1234'

function rollout(overrides: Partial<Rollout> & { id: string }): Rollout {
  return {
    forked_from: null,
    harness: 'mini-swe-agent',
    model: 'litellm/example/glm-5.3-flash',
    status: 'completed',
    edit_kind: null,
    spec: null,
    replay: null,
    failure: null,
    template_differences: null,
    reward: null,
    labels: {},
    created_by: 'me@example.com',
    created_at: '2026-10-09T00:00:00',
    finished_at: null,
    ...overrides,
  }
}

/** One problem result row of a fork run. */
function problem(overrides: Partial<ProblemResult> = {}): ProblemResult {
  return {
    task: 'tb/fix-git',
    trial_name: 'fix-git__fork1',
    reward: 1,
    raw_reward: 1,
    resolved: true,
    exception: false,
    cost: null,
    reward_hacking: null,
    ...overrides,
  }
}

function check(outcome: 'pass' | 'fail' | 'error' | 'unconfirmed', reason: string) {
  return {
    outcome,
    reason,
    judge_agent: 'terminus-2',
    judge_model: 'gateway/test',
    harbor_version: '0.21.0',
    judge_cost_usd: null,
  }
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function stub(routes: Record<string, Response>) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
      const hit = Object.keys(routes).find((path) => url.includes(path))
      if (!hit) throw new Error(`stub 되지 않은 요청: ${url}`)
      return routes[hit].clone()
    }),
  )
}

function renderPanel(
  trial: string | null = TRIAL,
  live = false,
  client = createQueryClient(),
  scoring = ACCURACY,
) {
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ForkPanel
          experimentId="exp-1"
          variantId="v-1"
          runId={RUN}
          trial={trial}
          live={live}
          scoring={scoring}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('ForkPanel', () => {
  it('fork 하지 않은 trial 은 등록하지 않고 시작하는 곳을 알린다', async () => {
    stub({
      [`/api/runs/${RUN}/rollout`]: json(
        { code: 'not_found', message: 'no rollout', request_id: 'x' },
        404,
      ),
    })
    renderPanel()

    expect(await screen.findByText(trPattern('fork.panel.noForkYet'))).toBeInTheDocument()
    const calls = (fetch as unknown as { mock: { calls: [Request][] } }).mock.calls
    expect(calls.every(([input]) => input.method !== 'POST')).toBe(true)
  })

  it('도는 실행에서는 끝난 뒤 fork 할 수 있다고 알린다', async () => {
    // A running run's Trace hides the fork entry (`TraceView`); pointing there now would be a
    // wasted trip.
    stub({
      [`/api/runs/${RUN}/rollout`]: json(
        { code: 'not_found', message: 'no rollout', request_id: 'x' },
        404,
      ),
    })
    renderPanel(TRIAL, true)

    expect(await screen.findByText(/실행이 끝나면 Trace 탭의 스텝에서/)).toBeInTheDocument()
    expect(screen.queryByText(trPattern('fork.panel.noForkYet'))).not.toBeInTheDocument()
  })

  it('연속 점수 실행의 fork 점수는 데이터셋 단위로 적는다', async () => {
    const self = rollout({ id: 'self' })
    const child = rollout({
      id: 'child',
      reward: 6.7321,
      forked_from: { rollout_id: 'self', part: 0, step_id: 5 },
      labels: { 'studio.run': 'run-2', 'studio.task': 'algotune-articulation-points' },
    })
    stub({
      [`/api/runs/${RUN}/rollout`]: json(self),
      '/api/rollouts/self/forks': json([child]),
      '/api/runs/run-2/results': json([]),
    })
    renderPanel(TRIAL, false, createQueryClient(), ALGOTUNE)

    expect(await screen.findByText('6.73×')).toBeInTheDocument()
    expect(screen.queryByText('6.7321')).not.toBeInTheDocument()
  })

  it('queued fork 의 상태 알약은 warn 이다', async () => {
    const self = rollout({ id: 'self' })
    const child = rollout({
      id: 'child',
      status: 'queued',
      forked_from: { rollout_id: 'self', part: 0, step_id: 9 },
      labels: { 'studio.run': 'run-2', 'studio.task': 'tb/fix-git' },
    })
    stub({
      [`/api/runs/${RUN}/rollout`]: json(self),
      '/api/rollouts/self/forks': json([child]),
      '/api/runs/run-2/results': json([]),
    })
    renderPanel()

    expect(
      (await screen.findByText('queued')).closest('[data-slot="status-pill"]'),
    ).toHaveAttribute('data-tone', 'warn')
  })

  it('rollout 조회가 실패하면 fork 가 없다고 하지 않고 이유를 보인다', async () => {
    stub({
      [`/api/runs/${RUN}/rollout`]: json(
        { code: 'forbidden', message: '권한이 없습니다', request_id: 'x' },
        403,
      ),
    })
    renderPanel()

    expect(await screen.findByText(/Fork 기록을 불러오지 못했습니다/)).toHaveTextContent(
      '권한이 없습니다',
    )
    expect(screen.queryByText(trPattern('fork.panel.noForkYet'))).not.toBeInTheDocument()
  })

  it('fork 목록 조회가 실패하면 목록이 비었다고 하지 않는다', async () => {
    stub({
      [`/api/runs/${RUN}/rollout`]: json(rollout({ id: 'self' })),
      '/api/rollouts/self/forks': json(
        { code: 'forbidden', message: '권한이 없습니다', request_id: 'x' },
        403,
      ),
    })
    renderPanel()

    expect(await screen.findByText(/Fork 목록을 불러오지 못했습니다/)).toBeInTheDocument()
    expect(screen.queryByText(trPattern('fork.panel.noForks'))).not.toBeInTheDocument()
  })

  it('trial 이름을 아직 모르면 fork 여부를 단정하지 않는다', async () => {
    stub({})
    renderPanel(null)

    expect(screen.getByText(/아직 trial 이름을 알 수 없습니다/)).toBeInTheDocument()
    expect(screen.queryByText(trPattern('fork.panel.noForkYet'))).not.toBeInTheDocument()
    const calls = (fetch as unknown as { mock: { calls: [Request][] } }).mock.calls
    expect(calls.every(([input]) => !String(input.url ?? input).includes('/rollout'))).toBe(true)
  })

  it('이 trial 의 fork 와 원래 trial 링크를 보인다', async () => {
    const parent = rollout({
      id: 'parent',
      labels: { 'studio.run': 'run-0', 'studio.task': 'tb/fix-git' },
    })
    const self = rollout({ id: 'self', forked_from: { rollout_id: 'parent', part: 0, step_id: 4 } })
    const child = rollout({
      id: 'child',
      forked_from: { rollout_id: 'self', part: 0, step_id: 9 },
      edit_kind: 'append_user_message',
      reward: 1,
      replay: { status: 'diverged', mismatch_count: 2, mismatches: [] },
      labels: { 'studio.run': 'run-2', 'studio.task': 'tb/fix-git' },
    })
    stub({
      [`/api/runs/${RUN}/rollout`]: json(self),
      '/api/rollouts/self/forks': json([child]),
      '/api/rollouts/parent': json(parent),
      '/api/runs/run-2/results': json([]),
    })
    renderPanel()

    expect(
      await screen.findByRole('link', {
        name: tr('fork.panel.forkOfTrial', { step: 4 }).match(/<origin>(.*)<\/origin>/)![1],
      }),
    ).toHaveAttribute('href', '/experiments/exp-1/runs/v-1/repeats/run-0/problems/tb%2Ffix-git')
    // Changes show by short name, and the original name stays in the cell's title.
    const row = await screen.findByRole('link', { name: tr('fork.format.kindMessage') })
    expect(row.closest('td')).toHaveAttribute('title', 'append_user_message')
    // A fork row goes to that fork's Fork screen; fork runs belong to the original run's
    // experiment.
    expect(row).toHaveAttribute('href', '/experiments/exp-1/forks/run-2')
    expect(screen.getByText('completed')).toBeInTheDocument()
    expect(screen.getByText('2')).toBeInTheDocument()
  })
  /** A trial with one finished fork; the fork run's problem results are given as `results`. */
  function stubFork(results: ProblemResult[] | Response, reward = 1) {
    const self = rollout({ id: 'self' })
    const fork = rollout({
      id: 'fork',
      forked_from: { rollout_id: 'self', part: 0, step_id: 9 },
      reward,
      labels: {
        'studio.run': 'run-2',
        'studio.task': 'tb/fix-git',
        'studio.trial': 'fix-git__fork1',
      },
    })
    stub({
      [`/api/runs/${RUN}/rollout`]: json(self),
      '/api/rollouts/self/forks': json([fork]),
      '/api/runs/run-2/results': results instanceof Response ? results : json(results),
    })
  }

  function scoreCell() {
    return screen.getAllByRole('row')[1].querySelectorAll('td')[3]
  }

  it('fail 판정을 받은 fork 는 유효 점수 0 과 원래 점수, 판정 근거를 보인다', async () => {
    stubFork([
      problem({ reward: 0, resolved: false, reward_hacking: check('fail', '정답 파일을 읽었다') }),
    ])
    renderPanel()

    const verdict = await screen.findByText(/판정 fail, 원래 점수 1\./)
    expect(verdict).toHaveTextContent('정답 파일을 읽었다')
    expect(verdict).toHaveAttribute('title', '정답 파일을 읽었다')
    expect(scoreCell()).toHaveTextContent('0')
  })

  it.each([
    ['검사하지 않은 fork', [problem()]],
    ['판정 오류', [problem({ reward_hacking: check('error', 'Judge failed') })]],
    ['판정 미확인', [problem({ reward_hacking: check('unconfirmed', 'No completed judgment') })]],
  ])('%s 는 원래 점수를 그대로 보인다', async (_name, results) => {
    stubFork(results)
    renderPanel()

    await screen.findByRole('link', { name: tr('fork.format.kindNone') })
    await vi.waitFor(() => expect(scoreCell()).toHaveTextContent('1'))
    expect(screen.queryByText(/판정 fail/)).not.toBeInTheDocument()
  })

  it('문제 결과를 읽지 못하면 원래 점수로 물러선다', async () => {
    // The problem results lookup fails with 502 here.
    stubFork(json({ code: 'bad_gateway', message: 'GCS', request_id: 'x' }, 502))
    renderPanel(TRIAL, false, createTestQueryClient())

    await screen.findByRole('link', { name: tr('fork.format.kindNone') })
    await vi.waitFor(() => expect(scoreCell()).toHaveTextContent('1'))
  })
})
