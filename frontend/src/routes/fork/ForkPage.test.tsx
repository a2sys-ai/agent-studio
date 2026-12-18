import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import type { Rollout } from '@/api/queries/rollouts'
import { createQueryClient } from '@/app/queryClient'
import { CrumbsProvider, useCurrentCrumbs } from '@/layouts/crumbs'
import { ForkPage } from '@/routes/fork/ForkPage'
import { kindLabelOf } from '@/routes/fork/format'
import { makeRun } from '@/test/runs'
import { ALGOTUNE } from '@/test/scoring'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trText } from '@/test/tr'

const ORIGINAL = makeRun({
  run_id: 'orig',
  id: 'orig-run',
  variant_id: 'var-1',
  experiment_id: 'exp-1',
  agent_name: 'hj-harness',
  agent_git_sha: 'd8e4a12aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
  model: 'openrouter/upstage/solar-pro4',
})
const FORK_RUN = makeRun({
  run_id: 'fork',
  id: 'fork-run',
  kind: 'fork',
  rollout_id: 'fork-rollout',
  variant_id: 'var-1',
  experiment_id: 'exp-1',
  agent_name: 'hj-harness',
  agent_runtime: 'mini-swe-agent',
  model: 'openrouter/upstage/solar-pro4',
  task_names: ['tb/fix-git'],
  created_at: '2026-11-02T00:00:00',
})

const base = {
  harness: 'mini-swe-agent',
  model: 'openrouter/upstage/solar-pro4',
  template_differences: null,
  created_by: 'me@example.com',
  created_at: '2026-11-01T00:00:00',
  finished_at: null,
}
const ROOT: Rollout = {
  ...base,
  id: 'root-rollout',
  forked_from: null,
  status: 'completed',
  edit_kind: null,
  spec: null,
  replay: null,
  failure: null,
  reward: 0,
  labels: {
    'studio.run': 'orig-run',
    'studio.trial': 'fix-git__orig',
    'studio.task': 'tb/fix-git',
  },
}
const FORK: Rollout = {
  ...base,
  id: 'fork-rollout',
  forked_from: { rollout_id: ROOT.id, part: 0, step_id: 2 },
  status: 'completed',
  edit_kind: 'append_user_message',
  spec: { replay: { strict: true } },
  replay: { status: 'matched', mismatch_count: 0, mismatches: null },
  failure: null,
  reward: 1,
  labels: {
    'studio.run': 'fork-run',
    'studio.trial': 'fix-git__fork',
    'studio.task': 'tb/fix-git',
  },
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function stub(fork: Rollout = FORK, rolloutStatus = 200, forkRun = FORK_RUN, problemStatus = 200) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
      if (url.endsWith('/api/runs')) return json([ORIGINAL, forkRun])
      if (url.endsWith('/api/runs/fork-run')) return json(forkRun)
      if (url.endsWith('/api/runs/unknown'))
        return json(
          { code: 'validation_failed', message: 'The request does not match the schema.' },
          422,
        )
      if (url.includes('/api/runtimes')) return json([])
      if (url.endsWith(`/api/rollouts/${FORK.id}`))
        return rolloutStatus === 200
          ? json(fork)
          : json({ code: 'forbidden', message: '권한이 없습니다' }, rolloutStatus)
      if (url.endsWith(`/api/rollouts/${ROOT.id}`)) return json(ROOT)
      if (url.includes('/api/runs/fork-run/problems')) {
        if (problemStatus !== 200)
          return json({ code: 'forbidden', message: '권한이 없습니다' }, problemStatus)
        return json({
          task: 'tb/fix-git',
          trial_name: 'fix-git__fork',
          reward: 1,
          resolved: true,
          tests: [
            { name: 'test_fix_git', status: 'passed', duration_ms: 864 },
            { name: 'test_idempotent', status: 'passed', duration_ms: 2574.4341199998852971 },
          ],
        })
      }
      if (url.includes('/trace/inherited')) return json([])
      if (url.includes('/trace')) return json({ trace_id: null, nodes: [] })
      throw new Error(`stub 되지 않은 요청: ${url}`)
    }),
  )
}

function CrumbsProbe() {
  const crumbs = useCurrentCrumbs()
  return (
    <p data-testid="crumbs">
      {(crumbs ?? []).map((c) => `${c.label}${c.suffix ?? ''}=${c.to}`).join(' | ')}
    </p>
  )
}

function renderAt(path: string) {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <CrumbsProvider>
          <CrumbsProbe />
          <Routes>
            <Route path="/experiments" element={<p>experiments list</p>} />
            <Route path="/experiments/:experimentId/forks/:runId" element={<ForkPage />} />
            <Route path="/experiments/:experimentId/forks/:runId/trace" element={<ForkPage />} />
          </Routes>
        </CrumbsProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('ForkPage', () => {
  it('없는 Fork id 는 그 자리에서 Page Not Found 를 보인다', async () => {
    stub()
    renderAt('/experiments/exp-1/forks/unknown')

    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })

  it('실행을 읽지 못해도 뒤로 가기는 Experiment Overview 로 간다', async () => {
    stub()
    const stubbed = globalThis.fetch
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input instanceof Request ? input.url : input).endsWith('/api/runs/fork-run')
          ? json({ code: 'forbidden', message: '권한이 없습니다' }, 403)
          : stubbed(input),
      ),
    )
    renderAt('/experiments/exp-1/forks/fork-run')

    expect(await screen.findByText('Fork not found')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /\(으\)로 돌아가기$/ })).toHaveAttribute(
      'href',
      '/experiments/exp-1',
    )
  })

  it('연속 점수 fork 의 Outcome 은 reward 를 데이터셋 단위로 적는다', async () => {
    stub({ ...FORK, reward: 6.7321 }, 200, { ...FORK_RUN, mean_scored: true, scoring: ALGOTUNE })
    renderAt('/experiments/exp-1/forks/fork-run')

    expect(await screen.findByText(/reward 6\.73× · tests 2 \/ 2 passed/)).toBeInTheDocument()
    expect(screen.queryByText(/6\.7321/)).not.toBeInTheDocument()
  })

  it('fork 의 테스트 결과를 받지 못하면 Outcome 에 tests 0 / 0 passed 를 적지 않는다', async () => {
    stub(FORK, 200, FORK_RUN, 403)
    renderAt('/experiments/exp-1/forks/fork-run')

    expect(await screen.findByText(/tests – \/ – passed/)).toBeInTheDocument()
    expect(screen.queryByText(/tests 0 \/ 0 passed/)).not.toBeInTheDocument()
  })

  it('머리, 계보 한 줄, 테스트 결과와 Trial 을 보인다', async () => {
    stub()
    renderAt('/experiments/exp-1/forks/fork-run')

    expect(await screen.findByRole('heading', { name: 'fix-git' })).toBeInTheDocument()
    expect(await screen.findByText('resolved')).toBeInTheDocument()
    // The header's Run label belongs to the original Run; the fork follows that Run group.
    expect(await screen.findByText('hj-harness @ d8e4a12 · solar-pro4')).toBeInTheDocument()
    expect(screen.getByTestId('crumbs').textContent).toMatch(
      /^Experiments=\/experiments \| .+=\/experiments\/exp-1 \| .+#1=\/experiments\/exp-1\/runs\/var-1\/repeats\/orig-run$/,
    )
    // The lineage's original trial is that repeat's problem screen.
    const origin = await screen.findByRole('link', { name: '원래 trial' })
    expect(origin).toHaveAttribute(
      'href',
      '/experiments/exp-1/runs/var-1/repeats/orig-run/problems/tb%2Ffix-git',
    )
    expect(origin.closest('p')).toHaveTextContent(
      trText('fork.lineage.fromTrial', {
        step: 2,
        part: '',
        kind: kindLabelOf('append_user_message'),
        model: 'openrouter/upstage/solar-pro4',
      }),
    )

    expect(await screen.findByText('test_fix_git')).toBeInTheDocument()
    expect(screen.getByText('864 ms')).toBeInTheDocument()
    expect(screen.getByText('2574 ms')).toBeInTheDocument()
    expect(screen.getByText(/reward 1 · tests 2 \/ 2 passed/)).toBeInTheDocument()
    const trial = screen.getByText('Trial', { selector: 'h2' }).closest('section')!
    expect(within(trial).getByText('fix-git__fork')).toBeInTheDocument()
    expect(within(trial).getByText('on')).toBeInTheDocument()
  })

  it('replay 에서 멈춘 fork 는 멈춘 종류와 이유를 보이고 채점하지 않았다고 적는다', async () => {
    stub({
      ...FORK,
      status: 'failed',
      reward: null,
      failure: { kind: 'replay_mismatch', message: '스텝 1 의 replay 결과가 기록과 다릅니다' },
    })
    renderAt('/experiments/exp-1/forks/fork-run')

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('replay_mismatch')
    expect(alert).toHaveTextContent('스텝 1 의 replay 결과가 기록과 다릅니다')
    expect(screen.getByText(tr('fork.page.replayFailed'))).toBeInTheDocument()
    expect(screen.queryByText('test_fix_git')).not.toBeInTheDocument()
  })

  it('rollout 을 읽지 못하면 Outcome 칸에 Skeleton 대신 이유를 적는다', async () => {
    stub(FORK, 403)
    renderAt('/experiments/exp-1/forks/fork-run')

    expect(await screen.findByText(/Fork 결과를 불러오지 못했습니다/)).toHaveTextContent(
      '권한이 없습니다',
    )
    expect(document.querySelector('[data-slot="skeleton"]')).not.toBeInTheDocument()
  })

  it('Trace 탭은 주소로 열리고 탭 링크가 오간다', async () => {
    stub()
    renderAt('/experiments/exp-1/forks/fork-run/trace')

    const trace = await screen.findByRole('tab', { name: 'Trace' })
    expect(trace).toHaveAttribute('aria-selected', 'true')
    // The fork screen's Trace always sits beside its parent (here the original problem).
    expect(
      await screen.findByText(tr('trace.forkCompare.pointStep', { step: 2 })),
    ).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: tr('trace.view.pickLeft') })).toHaveTextContent(
      tr('trace.view.original'),
    )

    await userEvent.click(screen.getByRole('tab', { name: 'Overview' }))
    expect(await screen.findByText('test_fix_git')).toBeInTheDocument()
  })
})
