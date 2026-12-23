import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useParams, useSearchParams } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { ProblemResult, RunDetail, RunProgress, RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { Toaster } from '@/components/ui/toast'
import i18n from '@/i18n'
import { CrumbsProvider, useCurrentCrumbs } from '@/layouts/crumbs'
import { RunPage } from '@/routes/runs/RunPage'
import { makeRun } from '@/test/runs'
import { ALGOTUNE, REVIEWBENCH, SLDBENCH } from '@/test/scoring'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trPattern } from '@/test/tr'

const EXPERIMENT = 'x1'
const VARIANT = 'v1'
const TASKS = ['fix-git', 'mailman', 'chem-rf']

function repeat(n: number, overrides: Partial<RunDetail> = {}) {
  return makeRun({
    run_id: `rep-${n}`,
    id: `r${n}`,
    experiment_id: EXPERIMENT,
    variant_id: VARIANT,
    agent_id: 'a1',
    agent_name: 'coder',
    agent_runtime: 'pi',
    agent_git_sha: 'f'.repeat(40),
    model: 'openrouter/z-ai/glm-5.2',
    task_names: TASKS,
    resolved: 2,
    done: 3,
    cost_usd: 1.5,
    created_at: `2026-11-0${n}T00:00:00`,
    started_at: `2026-11-0${n}T01:00:00`,
    finished_at: `2026-11-0${n}T01:30:00`,
    ...overrides,
  })
}

const AGENT = {
  id: 'a1',
  experiment_id: EXPERIMENT,
  repo: 'example/coder',
  branch: 'main',
  entry_file: null,
  creator: 'jin',
}

/** A fork branched from another repeat; same Run group, but not a repeat. */
const FORK = makeRun({
  run_id: 'fork-1',
  id: 'f1',
  kind: 'fork',
  rollout_id: 'ro-fork',
  experiment_id: EXPERIMENT,
  variant_id: VARIANT,
  status: 'completed',
  resolved: 1,
  done: 1,
  task_names: ['fix-git'],
  created_at: '2026-11-09T00:00:00',
})

const RESULTS: Record<string, ProblemResult[]> = {
  r1: [
    {
      task: 'terminal-bench/fix-git',
      trial_name: 'fix-git__a',
      reward: 1,
      resolved: true,
      exception: false,
      cost: 0.1,
      llm_calls: 7,
      tool_calls: 4,
    },
    {
      task: 'terminal-bench/mailman',
      trial_name: 'mailman__a',
      reward: 0,
      resolved: false,
      exception: false,
      cost: 0.2,
    },
    {
      task: 'terminal-bench/chem-rf',
      trial_name: 'chem-rf__a',
      reward: 1,
      resolved: true,
      exception: false,
      cost: 0.1,
    },
  ],
  r2: [
    {
      task: 'terminal-bench/fix-git',
      trial_name: 'fix-git__b',
      reward: 0,
      resolved: false,
      exception: false,
      cost: 0.1,
    },
    {
      task: 'terminal-bench/mailman',
      trial_name: 'mailman__b',
      reward: 0,
      resolved: false,
      exception: false,
      cost: 0.2,
    },
    {
      task: 'terminal-bench/chem-rf',
      trial_name: 'chem-rf__b',
      reward: 1,
      resolved: true,
      exception: false,
      cost: 0.1,
    },
  ],
}

const MEAN_RESULTS: ProblemResult[] = TASKS.map((task) => ({
  task: `terminal-bench/${task}`,
  trial_name: `${task}__m`,
  reward: 0.5,
  resolved: false,
  exception: false,
  cost: 0.1,
}))

const PROGRESS: RunProgress = {
  updated_at: '2026-11-03T01:10:00+00:00',
  total: 3,
  trials: [
    {
      task: 'terminal-bench/fix-git',
      trial: 'fix-git__c',
      phase: 'done',
      trace_id: null,
      reward: 1,
      exception: false,
    },
    {
      task: 'terminal-bench/mailman',
      trial: 'mailman__c',
      phase: 'agent',
      trace_id: null,
      reward: null,
      exception: null,
    },
  ],
  usage: { tokens_input: 1000, tokens_output: 100, tokens_cached: null, cost_usd: 0.3 },
  priced_spans: false,
}

let runs: RunSummary[] = []
/** Values only the detail read anew; the list does not poll, so its status lags. */
let details: Record<string, Partial<RunSummary>> = {}
let requests: { method: string; path: string; body: unknown }[] = []
let analyses: Record<string, string> = {}
let refused = new Set<string>()
let repeatNotConfigured = false
let causes: Record<string, Record<string, string>> = {}
let results: Record<string, ProblemResult[]> = RESULTS
/** `<run id><뒤 경로>` 가 403 으로 거절되거나(failed), 답이 오지 않는다(pending). */
let unanswered: Record<string, 'pending' | 'failed' | 'missing'> = {}
let grafana: string | null = null
let logResponse: Record<string, unknown> = {}
let logStatus = 200
/** Run data bundle requests are refused with 500. */
let bundleRefused = false
/** When set, the run data bundle response waits until this resolves. */
let bundleHeld: Promise<void> | null = null
/** Path and query of every table export request, in order. */
let exports: string[] = []

function analysisRow(runId: string, task: string, status: string) {
  return {
    id: `an-${task}`,
    run_id: runId,
    task,
    status,
    attempts: 1,
    failure_kind: null,
    cause: status === 'succeeded' ? 'wrong_fix' : null,
    confidence: null,
    summary: null,
    next_step: null,
    evidence: [],
    model: null,
    cost_usd: null,
    tokens_input: null,
    tokens_output: null,
    error: null,
    created_at: '2026-11-08T00:00:00',
  }
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function stub() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = new URL(request.url, 'http://localhost')
      const path = url.pathname
      const method = request.method
      const text = method === 'GET' ? '' : await request.clone().text()
      requests.push({ method, path, body: text ? JSON.parse(text) : null })
      if (path === '/api/auth/me') return json(SIGNED_IN_ME)
      if (path === '/api/runtimes') return json([])
      if (path === '/api/task-sets') return json([])
      if (path === '/api/monitoring') return json({ grafana_url: grafana })
      if (path === `/api/experiments/${EXPERIMENT}`)
        return json({ id: EXPERIMENT, name: 'router-lab' })
      if (path === '/api/experiments/x1/agents/a1') return json(AGENT)
      if (path === '/api/experiments/x1/agents/a1/commits')
        return json([{ sha: 'f'.repeat(40), message: 'r0 baseline' }])
      if (path.startsWith('/api/experiments/x1/agents/'))
        return path.endsWith('/commits') ? json([]) : json(null, 404)
      if (path === '/api/runs' && method === 'GET') return json(runs)
      if (path.startsWith('/api/run-variants/')) {
        if (method === 'DELETE') {
          runs = runs.filter((run) => run.variant_id !== VARIANT)
          return new Response(null, { status: 204 })
        }
        if (path.endsWith('/repeats'))
          return repeatNotConfigured
            ? json({ code: 'not_configured', message: 'bench is not configured.' }, 500)
            : json(repeat(9, { status: 'queued' }), 201)
        if (path.endsWith('.xlsx')) {
          exports.push(path + url.search)
          return new Response('xlsx', {
            headers: { 'content-disposition': `attachment; filename*=UTF-8''table.xlsx` },
          })
        }
        if (path.endsWith('/bundle'))
          return new Response('zip', {
            headers: { 'content-disposition': `attachment; filename*=UTF-8''${VARIANT}.zip` },
          })
        return json(runs.filter((run) => run.kind === 'benchmark'))
      }
      if (path === '/api/rollouts/ro-fork')
        return json({
          id: 'ro-fork',
          forked_from: { rollout_id: 'ro-orig', part: 0, step_id: 4 },
          harness: 'pi',
          model: 'openrouter/z-ai/glm-5.2',
          status: 'completed',
          edit_kind: 'append_user_message',
          reward: 1,
          failure: null,
          labels: { 'studio.run': 'f1', 'studio.task': 'terminal-bench/fix-git' },
        })
      if (path === '/api/rollouts/ro-orig')
        return json({
          id: 'ro-orig',
          forked_from: null,
          labels: { 'studio.run': 'r1', 'studio.task': 'terminal-bench/fix-git' },
        })
      const match = path.match(/^\/api\/runs\/([^/]+)(\/.*)?$/)
      if (match) {
        const [, id, rest = ''] = match
        const run = runs.find((item) => item.id === id)
        if (!run) return json({ message: 'Run not found.' }, 404)
        if (method === 'GET' && unanswered[`${id}${rest}`] === 'pending')
          return new Promise<Response>(() => {})
        if (method === 'GET' && unanswered[`${id}${rest}`] === 'failed')
          return json({ code: 'forbidden', message: '권한이 없습니다' }, 403)
        if (method === 'GET' && unanswered[`${id}${rest}`] === 'missing')
          return json({ detail: 'x' }, 404)
        if (rest === '/stop') return json({ ...run, status: 'stopped' })
        if (rest === '/results') return json(results[id] ?? (run.mean_scored ? MEAN_RESULTS : []))
        if (rest === '/progress')
          return run.status === 'running' ? json(PROGRESS) : json({ detail: 'x' }, 404)
        if (rest === '/causes')
          return json(causes[id] ?? (id === 'r1' ? { 'terminal-bench/mailman': 'wrong_fix' } : {}))
        if (rest === '/analyses') return json(analyses)
        if (rest === '/problems/analysis') {
          const task = url.searchParams.get('task') ?? ''
          if (method === 'POST' && refused.has(task)) return json({ message: 'boom' }, 500)
          if (method === 'POST' && !['pending', 'running'].includes(analyses[task] ?? ''))
            analyses = { ...analyses, [task]: 'pending' }
          const status = analyses[task]
          if (!status) return json({ message: 'No analysis.' }, 404)
          return json(analysisRow(id, task, status), method === 'POST' ? 202 : 200)
        }
        if (rest === '/log') return json(logResponse, logStatus)
        if (rest === '/reward-checks') return json([])
        if (rest === '/bundle' && bundleHeld) await bundleHeld
        if (rest === '/bundle' && bundleRefused) return json({ detail: 'boom' }, 500)
        if (rest === '/bundle')
          return new Response('zip', {
            headers: { 'content-disposition': `attachment; filename*=UTF-8''${id}.zip` },
          })
        if (rest === '' && method === 'DELETE') {
          runs = runs.filter((item) => item.id !== id)
          return new Response(null, { status: 204 })
        }
        if (rest === '') return json({ ...run, ...details[id] })
      }
      throw new Error(`unstubbed request: ${method} ${path}`)
    }),
  )
}

function Probe({ name }: { name: string }) {
  const params = useParams()
  const [search] = useSearchParams()
  return (
    <p>
      {name} {Object.values(params).join(' ')} {search.toString()}
    </p>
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
  const client = createQueryClient()
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <CrumbsProvider>
          <CrumbsProbe />
          <Toaster />
          <Routes>
            <Route path="/experiments/:experimentId/runs/:variantId" element={<RunPage />} />
            <Route
              path="/experiments/:experimentId/runs/:variantId/repeats/:runId"
              element={<RunPage />}
            />
            <Route
              path="/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task"
              element={<Probe name="problem" />}
            />
            <Route path="/experiments/:experimentId/forks/:runId" element={<Probe name="fork" />} />
            <Route path="/experiments/:experimentId/compare" element={<Probe name="compare" />} />
            <Route path="/experiments/:experimentId" element={<Probe name="experiment" />} />
            <Route path="/experiments" element={<p>experiments list</p>} />
          </Routes>
        </CrumbsProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return client
}

const ALL = `/experiments/${EXPERIMENT}/runs/${VARIANT}`
const repeatAt = (id: string) => `${ALL}/repeats/${id}`

/** The action row has only Stop and Monitor; the rest are in the More actions menu. */
async function menuItem(user: ReturnType<typeof userEvent.setup>, name: string | RegExp) {
  await user.click(await screen.findByRole('button', { name: 'More actions' }))
  return screen.findByRole('menuitem', { name })
}

beforeEach(() => {
  requests = []
  details = {}
  analyses = {}
  refused = new Set()
  repeatNotConfigured = false
  causes = {}
  results = RESULTS
  unanswered = {}
  grafana = null
  logResponse = { content: '[harbor] log line\n[warn] slow\n[error] boom\n' }
  logStatus = 200
  bundleRefused = false
  bundleHeld = null
  exports = []
  runs = [
    repeat(1),
    repeat(2),
    repeat(3, { status: 'running', resolved: 0, done: 0, finished_at: null }),
    FORK,
  ]
  stub()
})

describe('없는 id', () => {
  it('Run 이 없으면 그 자리에서 Page Not Found 를 보인다', async () => {
    renderAt(`/experiments/${EXPERIMENT}/runs/unknown`)

    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })

  it('반복이 없으면 그 자리에서 Page Not Found 를 보인다', async () => {
    renderAt(`${ALL}/repeats/unknown`)

    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })
})

describe('Run 전체', () => {
  it('fork 실행은 Success rate 와 반복 수에 들어가지 않는다', async () => {
    renderAt(ALL)

    expect(await screen.findByRole('tab', { name: /All · 3 repeats/ })).toBeInTheDocument()
    // The mean of the two finished repeats; adding the fully solved fork (1/1) would raise the mean
    // and make the finished count three.
    const kpi = screen
      .getByText('Success rate')
      .closest('[data-slot=statistic-item]') as HTMLElement
    expect(kpi).toHaveTextContent('67%')
    expect(kpi).toHaveTextContent('2 of 3 repeats finished')
    expect(screen.queryByRole('tab', { name: /#4/ })).not.toBeInTheDocument()
  })

  it('Repeats 표는 반복마다 한 줄이고 행을 누르면 그 반복이 열린다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    const panel = (await screen.findByRole('heading', { name: 'Repeats' })).closest(
      'section',
    ) as HTMLElement
    const rows = within(panel).getAllByRole('row').slice(1)
    expect(rows).toHaveLength(3)
    await user.click(rows[1])
    expect(await screen.findByRole('tab', { name: /#2/, selected: true })).toBeInTheDocument()
  })

  it('문제 × 반복 행렬은 반복마다 결과가 갈린 task 를 위에 두고 칸이 그 반복의 문제를 산출물의 task 이름으로 연다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    const section = (await screen.findByRole('heading', { name: 'Problems × repeats' })).closest(
      'section',
    ) as HTMLElement
    await waitFor(() =>
      expect(within(section).getByRole('radio', { name: 'Flaky (1)' })).toBeInTheDocument(),
    )
    const body = within(section).getAllByRole('row').slice(1)
    // The running third repeat counts only finished trials from the progress. fix-git passed in the
    // first, failed in the second and passed in the third.
    expect(body[0]).toHaveTextContent('fix-git')
    expect(body[0]).toHaveTextContent('2/3')
    expect(within(section).getByText('wrong fix, 원인 미분류')).toBeInTheDocument()

    await user.click(within(section).getByRole('radio', { name: 'Always solved (1)' }))
    expect(within(section).getAllByRole('row').slice(1)).toHaveLength(1)
    await user.click(within(section).getByRole('link', { name: '#2 resolved' }))
    expect(
      await screen.findByText(`problem ${EXPERIMENT} ${VARIANT} r2 terminal-bench/chem-rf`),
    ).toBeInTheDocument()
  })

  it('Stop 은 Run 의 도는 반복 전부를 멈춘다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await screen.findByRole('button', { name: 'Stop' }))
    await waitFor(() =>
      expect(requests).toContainEqual(
        expect.objectContaining({ method: 'POST', path: `/api/run-variants/${VARIANT}/stop` }),
      ),
    )
    expect(requests.some((r) => r.path.endsWith('/r3/stop'))).toBe(false)
  })

  it('Delete 는 확인 뒤 반복 전부를 지우고 그 Run 이 속한 실험의 Compare 탭으로 간다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await menuItem(user, 'Delete'))
    const dialog = screen.getByRole('dialog', { name: tr('runs.deleteDialog.titleRun') })
    expect(dialog).toHaveTextContent(
      '반복 3개, fork 1개의 실행 기록, 실행 전용 키, 진행 중이던 작업',
    )
    expect(dialog).toHaveTextContent(tr('runs.deleteDialog.kept'))
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }))

    expect(await screen.findByText(`compare ${EXPERIMENT}`)).toBeInTheDocument()
    expect(requests).toContainEqual(
      expect.objectContaining({ method: 'DELETE', path: `/api/run-variants/${VARIANT}` }),
    )
  })

  it('Duplicate 는 이 Run 의 마지막 반복으로 채운 Add runs 를 연다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await menuItem(user, 'Duplicate'))
    expect(
      await screen.findByText(`experiment ${EXPERIMENT} add_runs=1&from=r3`),
    ).toBeInTheDocument()
  })

  it('Add repeat 는 같은 Run 에 반복을 하나 더한다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await menuItem(user, 'Add repeat'))
    await waitFor(() =>
      expect(requests).toContainEqual(
        expect.objectContaining({ method: 'POST', path: `/api/run-variants/${VARIANT}/repeats` }),
      ),
    )
  })

  it('fork 가 남는 Run 의 마지막 반복을 지울 때는 Run 도 사라진다고 알리지 않는다', async () => {
    const user = userEvent.setup()
    runs = [repeat(1), FORK]
    renderAt(repeatAt('r1'))

    await user.click(await menuItem(user, 'Delete #1'))
    expect(screen.getByRole('dialog')).toHaveTextContent(
      tr('runs.deleteDialog.goneRepeat', { number: 1 }),
    )
    expect(screen.getByRole('dialog')).not.toHaveTextContent('마지막 반복이므로')
  })

  it('반복 화면의 Delete 는 그 반복 하나만 지우고 Run 화면으로 간다', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r1'))

    await user.click(await menuItem(user, 'Delete #1'))
    const dialog = screen.getByRole('dialog', { name: tr('runs.deleteDialog.titleRepeat') })
    expect(dialog).toHaveTextContent(tr('runs.deleteDialog.goneRepeat', { number: 1 }))
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }))

    expect(await screen.findByRole('tab', { name: /All · 2 repeats/ })).toBeInTheDocument()
    // Repeat and Run screens are the same RunScreen, so an open confirmation must not stay as a Run
    // deletion.
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(requests).toContainEqual(
      expect.objectContaining({ method: 'DELETE', path: '/api/runs/r1' }),
    )
    expect(
      requests.some((r) => r.method === 'DELETE' && r.path.startsWith('/api/run-variants/')),
    ).toBe(false)
    // The deleted repeat's detail is not read again.
    const at = requests.findIndex((r) => r.method === 'DELETE')
    expect(requests.slice(at + 1).filter((r) => /^\/api\/runs\/r1(\/|$)/.test(r.path))).toEqual([])
  })

  it('마지막 반복을 지우면 Run 도 사라진다고 알리고 Compare 탭으로 간다', async () => {
    const user = userEvent.setup()
    runs = [repeat(1)]
    renderAt(repeatAt('r1'))

    await user.click(await menuItem(user, 'Delete #1'))
    expect(screen.getByRole('dialog')).toHaveTextContent(
      tr('runs.deleteDialog.goneLastRepeat').replace(/^\. /, ''),
    )
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))

    expect(await screen.findByText(`compare ${EXPERIMENT}`)).toBeInTheDocument()
    expect(requests).toContainEqual(
      expect.objectContaining({ method: 'DELETE', path: '/api/runs/r1' }),
    )
  })

  it('Delete 뒤에는 지운 반복과 fork 의 상세를 다시 읽지 않는다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await menuItem(user, 'Delete'))
    await user.click(screen.getByRole('button', { name: 'Delete' }))
    await screen.findByText(`compare ${EXPERIMENT}`)

    const at = requests.findIndex((r) => r.method === 'DELETE')
    expect(at).toBeGreaterThanOrEqual(0)
    expect(
      requests.slice(at + 1).filter((r) => /^\/api\/runs\/(r[123]|f1)(\/|$)/.test(r.path)),
    ).toEqual([])
  })

  it('Add repeat 가 실행 설정 없음으로 거절되면 일괄 제출과 같은 한국어 문장을 보인다', async () => {
    const user = userEvent.setup()
    repeatNotConfigured = true
    renderAt(ALL)

    await user.click(await menuItem(user, 'Add repeat'))
    expect(await screen.findByText(tr('common.runRefusal.notConfigured'))).toBeInTheDocument()
    expect(screen.queryByText('bench is not configured.')).not.toBeInTheDocument()
  })

  it('반복이 10개인 Run 은 Add repeat 가 비활성이다', async () => {
    const user = userEvent.setup()
    runs = Array.from({ length: 10 }, (_, i) => repeat(i + 1))
    renderAt(ALL)

    expect(await menuItem(user, 'Add repeat')).toHaveAttribute('data-disabled')
  })

  it('Download run data 가 실패하면 준비 알림을 닫고 오류 창을 띄우고, 성공하면 메뉴를 닫고 준비 중과 시작을 차례로 알린다', async () => {
    const user = userEvent.setup()
    // jsdom lacks both functions.
    URL.createObjectURL = () => 'blob:x'
    URL.revokeObjectURL = () => {}
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    bundleRefused = true
    renderAt(repeatAt('r1'))

    await user.click(await menuItem(user, /^Download run data/))
    const failed = await screen.findByRole('dialog')
    expect(failed).toHaveTextContent(tr('runs.bundleDownload.failedTitle'))
    await waitFor(() =>
      expect(screen.queryByText(tr('runs.page.bundlePreparing'))).not.toBeInTheDocument(),
    )
    expect(screen.queryByText(tr('runs.page.bundleStarted'))).not.toBeInTheDocument()
    await user.click(within(failed).getByRole('button', { name: tr('runs.bundleDownload.close') }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    bundleRefused = false
    let release = () => {}
    bundleHeld = new Promise((resolve) => (release = resolve))
    await user.click(await menuItem(user, /^Download run data/))
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(await screen.findByText(tr('runs.page.bundlePreparing'))).toBeInTheDocument()
    release()
    // The toast in the same place changes; the preparing toast does not stay and pile up.
    expect(await screen.findByText(tr('runs.page.bundleStarted'))).toBeInTheDocument()
    expect(screen.queryByText(tr('runs.page.bundlePreparing'))).not.toBeInTheDocument()
    expect(requests.map((r) => r.path)).toContain('/api/runs/r1/bundle')
    click.mockRestore()
  })

  it('All 화면의 Download run data 는 반복 전부를 요청 한 번으로 받는다', async () => {
    const user = userEvent.setup()
    URL.createObjectURL = () => 'blob:x'
    URL.revokeObjectURL = () => {}
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    runs = [repeat(1), repeat(2)]
    renderAt(ALL)

    await user.click(await menuItem(user, /^Download run data/))
    expect(await screen.findByText(tr('runs.page.bundleStarted'))).toBeInTheDocument()
    const bundles = requests.filter((r) => r.path.endsWith('/bundle')).map((r) => r.path)
    expect(bundles).toEqual([`/api/run-variants/${VARIANT}/bundle`])
    expect(click).toHaveBeenCalledTimes(1)
    click.mockRestore()
  })

  it('More actions 메뉴는 정해진 순서이고 Download run data 에만 설명이 붙는다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await screen.findByRole('button', { name: 'More actions' }))
    const items = await screen.findAllByRole('menuitem')
    expect(items.map((item) => item.textContent)).toEqual([
      'Refresh status',
      'Add repeat',
      'Duplicate',
      `Download run data${tr('runs.page.downloadHint')}`,
      'Delete',
    ])
  })

  it('Grafana 주소가 없으면 Monitor 를 그리지 않는다', async () => {
    renderAt(repeatAt('r1'))

    await screen.findByRole('button', { name: 'More actions' })
    expect(screen.queryByText('Monitor')).not.toBeInTheDocument()
  })

  it('도는 반복이 있으면 10초마다 상태를 되찾는다', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      renderAt(ALL)
      await screen.findByRole('tab', { name: /All · 3 repeats/ })
      expect(requests.some((r) => r.path === '/api/runs/r3')).toBe(false)

      await vi.advanceTimersByTimeAsync(10_000)

      await waitFor(() =>
        expect(requests).toContainEqual(
          expect.objectContaining({ method: 'GET', path: '/api/runs/r3' }),
        ),
      )
    } finally {
      vi.useRealTimers()
    }
  })

  it('태그는 반복 전부의 합집합을 보이고 저장하면 그 목록을 보낸다', async () => {
    const user = userEvent.setup()
    runs = [repeat(1, { tags: ['a'] }), repeat(2, { tags: ['b'] })]
    renderAt(ALL)

    expect(await screen.findByText('a')).toBeInTheDocument()
    expect(screen.getByText('b')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: tr('runs.page.editTags') }))
    await user.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() =>
      expect(requests).toContainEqual({
        method: 'PATCH',
        path: `/api/run-variants/${VARIANT}`,
        body: { tags: ['a', 'b'] },
      }),
    )
  })

  it('태그 편집은 Run 의 반복 전부에 같은 목록을 단다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await screen.findByRole('button', { name: '+ Tag' }))
    await user.type(screen.getByLabelText('Tags'), 'baseline{Enter}')
    await user.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() =>
      expect(requests).toContainEqual({
        method: 'PATCH',
        path: `/api/run-variants/${VARIANT}`,
        body: { tags: ['baseline'] },
      }),
    )
  })
})

describe('목업과 맞춘 표시', () => {
  it('상단 경로와 뒤로 가기는 Experiment 이름(Overview)으로 간다', async () => {
    renderAt(ALL)

    await screen.findByRole('tab', { name: /All · 3 repeats/ })
    await waitFor(() =>
      expect(screen.getByTestId('crumbs').textContent).toBe(
        `Experiments=/experiments | router-lab=/experiments/${EXPERIMENT}`,
      ),
    )
    expect(
      screen.getByRole('link', { name: tr('common.backButton.label', { label: 'router-lab' }) }),
    ).toHaveAttribute('href', `/experiments/${EXPERIMENT}`)
  })

  it('Repeats 표의 Duration 은 도는 반복은 경과 시간을, 대기 반복은 0m 을 적는다', async () => {
    runs = [
      repeat(1),
      repeat(2, {
        status: 'running',
        started_at: new Date(Date.now() - 45 * 60_000).toISOString(),
        finished_at: null,
      }),
      repeat(3, { status: 'queued', started_at: null, finished_at: null }),
    ]
    renderAt(ALL)

    const panel = (await screen.findByRole('heading', { name: 'Repeats' })).closest(
      'section',
    ) as HTMLElement
    const rows = within(panel).getAllByRole('row').slice(1)
    expect(rows[0]).toHaveTextContent('30m')
    expect(rows[1]).toHaveTextContent('45m')
    expect(rows[2]).toHaveTextContent('0m')
  })

  it('끝난 반복이 없으면 행렬 자리에 Empty 를 그린다', async () => {
    runs = [repeat(1, { status: 'queued', started_at: null, finished_at: null })]
    renderAt(ALL)

    expect(await screen.findByText(tr('runs.allView.noFinished'))).toBeInTheDocument()
    expect(document.querySelector('[data-slot=empty]')).not.toBeNull()
  })

  it('행렬 머리의 반복 번호는 디자인 시스템 TextLink 다', async () => {
    renderAt(ALL)

    const section = (await screen.findByRole('heading', { name: 'Problems × repeats' })).closest(
      'section',
    ) as HTMLElement
    const link = await within(section).findByRole('link', { name: '#1' })
    expect(link).toHaveAttribute('data-slot', 'text-link')
  })

  it('삭제 확인의 영향은 디자인 시스템 영향 목록이다', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await user.click(await menuItem(user, 'Delete'))
    const impact = document.querySelector('[data-slot=dialog-impact]')
    expect(impact).not.toBeNull()
    expect(impact?.querySelectorAll('[data-slot=dialog-impact-row]')).toHaveLength(2)
  })

  it('Condition 은 Commit 메시지와 판정 모델을 적는다', async () => {
    const user = userEvent.setup()
    runs = [repeat(1)]
    renderAt(ALL)

    await user.click(await screen.findByText('Condition'))
    // Once in the header row and once in the Commit row.
    expect(await screen.findAllByText('r0 baseline')).toHaveLength(2)
  })

  it('반복 화면은 끝난 반복의 Duration 을 분으로 적고 Elapsed 타일이 없다', async () => {
    renderAt(repeatAt('r1'))

    const duration = (await screen.findByText('Duration')).closest(
      '[data-slot=statistic-item]',
    ) as HTMLElement
    expect(duration).toHaveTextContent('30m')
    expect(screen.queryByText('Elapsed')).not.toBeInTheDocument()
  })

  it('반복 화면 Duration 의 보조 문구는 문제별 걸린 초의 중앙값이다 (#747)', async () => {
    const seconds = [45, 125, null]
    results = {
      ...RESULTS,
      r1: RESULTS.r1.map((row, index) => ({ ...row, duration_seconds: seconds[index] })),
    }
    renderAt(repeatAt('r1'))

    const duration = (await screen.findByText('Duration')).closest(
      '[data-slot=statistic-item]',
    ) as HTMLElement
    await vi.waitFor(() => expect(duration).toHaveTextContent('1m 25s / task (median)'))
  })

  it('Problems 표의 Duration 칸은 걸린 시간을 보이고 같은 상태 안에서 오래 걸린 순이다', async () => {
    const seconds = [45, 30, 125]
    results = {
      ...RESULTS,
      r1: RESULTS.r1.map((row, index) => ({ ...row, duration_seconds: seconds[index] })),
    }
    renderAt(repeatAt('r1'))

    const table = (await screen.findByText('mailman')).closest('table') as HTMLElement
    const order = within(table)
      .getAllByRole('row')
      .slice(1, 4)
      .map((row) => row.querySelector('td')?.textContent)
    // Failures come first. The two passes are ordered by duration (chem-rf 125 seconds), not by
    // call count (fix-git 7).
    expect(order).toEqual(['mailman', 'chem-rf', 'fix-git'])
    const chem = within(table).getByText('chem-rf').closest('tr') as HTMLElement
    expect(chem).toHaveTextContent('2m 05s')
    expect(screen.getByText(trPattern('runs.repeatView.tableHint'))).toHaveTextContent(
      tr('runs.repeatView.orderAccuracy').trim(),
    )
  })

  it('걸린 초가 남지 않은 반복의 Duration 보조 문구는 비운다', async () => {
    renderAt(repeatAt('r1'))

    const duration = (await screen.findByText('Duration')).closest(
      '[data-slot=statistic-item]',
    ) as HTMLElement
    expect(duration).toHaveTextContent('—')
    expect(duration).not.toHaveTextContent('median')
  })

  it('도는 반복은 Elapsed 타일을 둔다', async () => {
    renderAt(repeatAt('r3'))

    const tile = (await screen.findByText('Elapsed')).closest(
      '[data-slot=statistic-item]',
    ) as HTMLElement
    expect(tile).toHaveTextContent(tr('runs.repeatView.inProgress'))
  })

  it('fork 하위 행은 배경, fork 태그, 스텝 라벨, 초 단위 시간을 보인다', async () => {
    runs = [
      repeat(1),
      { ...FORK, started_at: '2026-11-09T00:00:00Z', finished_at: '2026-11-09T00:00:42Z' },
    ]
    renderAt(repeatAt('r1'))

    const label = await screen.findByText(/스텝 4/)
    const row = label.closest('tr') as HTMLElement
    expect(row).toHaveClass('bg-primary-weak')
    expect(within(row).getByText('fork')).toHaveAttribute('data-slot', 'tag')
    expect(row).toHaveTextContent('42s')
  })

  it('fork 하위 행의 상태는 점수로 resolved 나 failed 이고 Turns 는 그 fork 의 호출 수다', async () => {
    results = {
      ...RESULTS,
      f1: [
        {
          task: 'terminal-bench/fix-git',
          trial_name: 'fix-git__f',
          reward: 1,
          resolved: true,
          exception: false,
          cost: 0.1,
          llm_calls: 19,
        },
      ],
    }
    runs = [repeat(1), FORK]
    renderAt(repeatAt('r1'))

    const row = (await screen.findByText(/스텝 4/)).closest('tr') as HTMLElement
    expect(within(row).getByText('resolved')).toBeInTheDocument()
    expect(within(row).queryByText('completed')).not.toBeInTheDocument()
    expect(await within(row).findByText('19')).toBeInTheDocument()
  })

  it('긴 manual taskset 라벨은 머리에서 digest 를 앞 8자리로 줄인다', async () => {
    runs = [
      repeat(1, {
        task_set_id: null,
        benchmark: 'terminal-bench/tb',
        subset: `sha256:${'7d'.repeat(32)}`,
      }),
    ]
    renderAt(ALL)

    expect(await screen.findByText(/sha256:7d7d7d7d · .*\(manual\)/)).toBeInTheDocument()
    expect(screen.queryByText(/7d7d7d7d7d/)).not.toBeInTheDocument()
  })

  it('중지된 반복은 Duration 보조 줄의 failed 에 든다', async () => {
    runs = [repeat(1, { status: 'stopped' })]
    renderAt(ALL)

    expect(await screen.findByText('0 running · 1 failed')).toBeInTheDocument()
  })

  it('Raw log 는 warn 과 error 줄을 칠하고 안쪽 스크롤 없이 모든 줄을 보인다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    renderAt(repeatAt('r1'))

    const warn = await screen.findByText(/\[warn\] slow/)
    const error = screen.getByText(/\[error\] boom/)
    expect(warn.className).toContain('oklch')
    expect(error.className).toContain('--code-error')
    // 실제 로그는 수천 줄이라 상한이 없으면 페이지가 로그 길이만큼 길어진다
    expect(warn.closest('.max-h-95')).toHaveClass('overflow-auto')
  })
})

describe('failure of an evicted runner', () => {
  const DISK = 'Evicted: The node was low on resource: ephemeral-storage. '

  it('shows the next step for low node disk and keeps the operator step and raw message under Details', async () => {
    const user = userEvent.setup()
    runs = [repeat(1, { status: 'failed', runner_exit_reason: DISK })]
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(tr('runs.repeatView.evictedDisk'))).toBeInTheDocument()
    const counts = { done: /\d+/, total: /\d+/, left: /\S+/ }
    expect(screen.getByText(trPattern('runs.repeatView.failedCounts', counts))).toBeInTheDocument()
    expect(
      screen.queryByText(trPattern('runs.repeatView.failedNote', counts)),
    ).not.toBeInTheDocument()
    const details = screen.getByText(tr('runs.repeatView.evictedDetails')).closest('details')
    expect(details).not.toHaveAttribute('open')
    await user.click(screen.getByText(tr('runs.repeatView.evictedDetails')))
    expect(details).toHaveAttribute('open')
    expect(details).toHaveTextContent(tr('runs.repeatView.evictedDiskStep'))
    expect(details).toHaveTextContent(DISK.trim())
  })

  it('shows the resource note and its operator step for an eviction that is not about disk', async () => {
    runs = [
      repeat(1, {
        status: 'failed',
        runner_exit_reason: 'Evicted: The node was low on resource: memory. ',
      }),
    ]
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(tr('runs.repeatView.evicted'))).toBeInTheDocument()
    expect(screen.queryByText(tr('runs.repeatView.evictedDisk'))).not.toBeInTheDocument()
    const details = screen.getByText(tr('runs.repeatView.evictedDetails')).closest('details')
    expect(details).toHaveTextContent(tr('runs.repeatView.evictedStep'))
    expect(details).not.toHaveTextContent(tr('runs.repeatView.evictedDiskStep'))
  })

  // kubelet's own wording for each kind of limit (`pkg/kubelet/eviction/helpers.go`).
  it.each([
    'Evicted: Pod ephemeral local storage usage exceeds the total limit of containers 4Gi. ',
    'Evicted: Container harbor exceeded its local ephemeral storage limit "4Gi". ',
    'Evicted: Usage of EmptyDir volume "jobs" exceeds the limit "4Gi". ',
  ])(
    'asks to split the problems, not to add node disk, when a run goes over its own disk limit: %s',
    async (reason) => {
      runs = [repeat(1, { status: 'failed', runner_exit_reason: reason })]
      renderAt(repeatAt('r1'))

      expect(await screen.findByText(tr('runs.repeatView.evictedDiskLimit'))).toBeInTheDocument()
      expect(screen.queryByText(tr('runs.repeatView.evictedDisk'))).not.toBeInTheDocument()
      const details = screen.getByText(tr('runs.repeatView.evictedDetails')).closest('details')
      expect(details).toHaveTextContent(tr('runs.repeatView.evictedDiskLimitStep'))
      expect(details).not.toHaveTextContent(tr('runs.repeatView.evictedDiskStep'))
    },
  )

  it('shows no eviction note for an ending that is not an eviction', async () => {
    runs = [repeat(1, { status: 'failed', runner_exit_reason: 'Error (exit code 1)' })]
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(tr('runs.repeatView.failedTitle'))).toBeInTheDocument()
    expect(screen.queryByText(tr('runs.repeatView.evictedDetails'))).not.toBeInTheDocument()
  })
})

describe('Raw log', () => {
  const STORED = /결과 저장소에 남긴 로그 파일\(job\.log\)/
  const pod = () => trPattern('runs.repeatView.logPod')

  it('저장된 로그 파일이면 그 파일을 읽는다고 안내한다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = { content: '[harbor] done\n', source: 'stored' }
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(STORED)).toBeInTheDocument()
    expect(screen.queryByText(pod())).not.toBeInTheDocument()
    expect(screen.queryByText(/GCS/)).not.toBeInTheDocument()
  })

  it('pod 로그면 마지막 줄만 보인다고 안내한다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = { content: '[harbor] trial 1 started\n', source: 'pod' }
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(pod())).toBeInTheDocument()
    expect(screen.queryByText(STORED)).not.toBeInTheDocument()
    expect(screen.getByText(/\[harbor\] trial 1 started/)).toBeInTheDocument()
  })

  it('러너 출력이 있으면 job.log 아래에 그 내용을 따로 보인다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = {
      content: '[harbor] done\n',
      source: 'stored',
      runner_output: '[harbor-runner 01:22:08] job.yaml 기록\n{"event": "runner_timing"}\n',
    }
    renderAt(repeatAt('r1'))

    const runnerLine = await screen.findByText(/\[harbor-runner 01:22:08\] job\.yaml 기록/)
    const runnerPanel = runnerLine.closest('[data-slot="code-panel"]')
    expect(runnerPanel).toHaveTextContent('runner-output.log')
    expect(runnerPanel).toHaveTextContent('runner_timing')
    expect(runnerPanel).not.toHaveTextContent('[harbor] done')
    expect(screen.getByText(/\[harbor\] done/).closest('[data-slot="code-panel"]')).not.toBe(
      runnerPanel,
    )
    expect(screen.getByText(/러너 출력입니다/)).toBeInTheDocument()
    expect(screen.getByText(STORED)).toBeInTheDocument()
  })

  it('job.log 없이 러너 출력만 있으면 job.log 가 없다고 하고 러너 출력을 보인다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = { content: '', runner_output: '[harbor-runner 01:22:08] 실행: harbor run\n' }
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(/\[harbor-runner 01:22:08\] 실행/)).toBeInTheDocument()
    expect(screen.getByText(/러너가 로그 파일\(job\.log\)을 남기지 않았습니다/)).toBeInTheDocument()
    expect(document.querySelectorAll('[data-slot="code-panel"]')).toHaveLength(1)
    expect(screen.queryByText(STORED)).not.toBeInTheDocument()
    expect(screen.queryByText(pod())).not.toBeInTheDocument()
  })

  it('비어 있는 job.log 가 저장돼 있으면 job.log 가 없다고 하지 않는다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = {
      content: '',
      source: 'stored',
      runner_output: '[harbor-runner 01:22:08] 실행\n',
    }
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(/\[harbor-runner 01:22:08\] 실행/)).toBeInTheDocument()
    expect(screen.getByText(STORED)).toBeInTheDocument()
    expect(screen.queryByText(/로그 파일\(job\.log\)을 남기지 않았습니다/)).not.toBeInTheDocument()
    expect(document.querySelectorAll('[data-slot="code-panel"]')).toHaveLength(2)
  })

  it('러너 출력이 없으면 러너 출력 칸을 보이지 않는다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = { content: '[harbor] done\n', source: 'stored' }
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(/\[harbor\] done/)).toBeInTheDocument()
    expect(screen.queryByText(/러너 출력입니다/)).not.toBeInTheDocument()
    expect(screen.queryByText('runner-output.log')).not.toBeInTheDocument()
  })

  it('서버가 남겨 둔 러너 pod 로그면 그 줄을 보이고 남겨 둔 것이라고 안내한다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = {
      content: '[harbor-runner 00:31:21] not starting harbor\n',
      source: 'kept',
      exit_reason: 'Error (exit code 1)',
    }
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(/서버가 남겨 둔 마지막 줄/)).toBeInTheDocument()
    expect(screen.getByText(/\[harbor-runner 00:31:21\] not starting harbor/)).toBeInTheDocument()
    expect(screen.queryByText(pod())).not.toBeInTheDocument()
  })

  it('러너 컨테이너가 끝난 사유가 있으면 로그 줄이 없어도 그 사유를 보인다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = {
      content: '',
      source: 'kept',
      exit_reason: 'StartError (exit code 128): exec: "/entrypoint.sh": no such file or directory',
    }
    renderAt(repeatAt('r1'))

    expect(
      await screen.findByText(
        tr('runs.repeatView.logExitReason', {
          reason: 'StartError (exit code 128): exec: "/entrypoint.sh": no such file or directory',
        }),
      ),
    ).toBeInTheDocument()
  })

  it('서버가 남겨 둔 로그 줄이 없으면 빈 로그 칸과 남겨 둔 줄 안내를 보이지 않는다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = { content: '', source: 'kept', exit_reason: 'StartError (exit code 128)' }
    renderAt(repeatAt('r1'))

    expect(
      await screen.findByText(
        tr('runs.repeatView.logExitReason', { reason: 'StartError (exit code 128)' }),
      ),
    ).toBeInTheDocument()
    expect(document.querySelectorAll('[data-slot="code-panel"]')).toHaveLength(0)
    expect(screen.queryByText(/서버가 남겨 둔 마지막 줄/)).not.toBeInTheDocument()
  })

  it('러너 pod 이 시작하지 못했으면 그 사유를 보인다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = {
      content: '',
      source: 'pod',
      waiting_reason: 'ErrImagePull: failed to pull image "runner:missing"',
    }
    renderAt(repeatAt('r1'))

    expect(
      await screen.findByText(
        tr('runs.repeatView.podWaiting', {
          reason: 'ErrImagePull: failed to pull image "runner:missing"',
        }),
      ),
    ).toBeInTheDocument()
    // There are no pod lines to read yet, so the panel does not say it shows the last ones.
    expect(screen.queryByText(pod())).not.toBeInTheDocument()
  })

  it('끝나지 않은 반복은 로그를 다시 읽는다', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
      logResponse = { content: '[harbor] trial 1 started\n', source: 'pod' }
      renderAt(repeatAt('r3'))
      await user.click(await screen.findByText('Raw log · harness · infra layer'))
      const logReads = () => requests.filter((r) => r.path === '/api/runs/r3/log').length
      await waitFor(() => expect(logReads()).toBe(1))

      await vi.advanceTimersByTimeAsync(10_000)

      await waitFor(() => expect(logReads()).toBeGreaterThanOrEqual(2))
    } finally {
      vi.useRealTimers()
    }
  })

  it('도는 반복의 로그를 다시 읽지 못하면 읽어 둔 로그를 남기고 오류를 함께 보인다', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
      logResponse = { content: '[harbor] trial 1 started\n', source: 'pod' }
      renderAt(repeatAt('r3'))
      await user.click(await screen.findByText('Raw log · harness · infra layer'))
      expect(await screen.findByText(/\[harbor\] trial 1 started/)).toBeInTheDocument()

      logResponse = { code: 'upstream', message: 'The cluster could not be reached.' }
      logStatus = 503
      // The re-read, then the app's two retries of a 5xx (1s, 2s).
      await vi.advanceTimersByTimeAsync(10_000)
      await vi.advanceTimersByTimeAsync(4_000)

      expect(
        await screen.findByText(trPattern('runs.repeatView.logStale', { message: /.*/ })),
      ).toBeInTheDocument()
      expect(screen.getByText(/The cluster could not be reached\./)).toBeInTheDocument()
      expect(screen.getByText(/\[harbor\] trial 1 started/)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('반복이 끝나면 pod 로그 대신 저장된 로그 파일을 다시 읽는다', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
      logResponse = { content: '[harbor] trial 1 started\n', source: 'pod' }
      renderAt(repeatAt('r3'))
      await user.click(await screen.findByText('Raw log · harness · infra layer'))
      expect(await screen.findByText(pod())).toBeInTheDocument()

      runs = runs.map((run) =>
        run.id === 'r3' ? { ...run, status: 'failed', finished_at: '2026-11-03T01:30:00' } : run,
      )
      logResponse = { content: '[error] verifier failed\n', source: 'stored' }
      await vi.advanceTimersByTimeAsync(10_000)

      expect(await screen.findByText(STORED)).toBeInTheDocument()
      expect(screen.getByText(/\[error\] verifier failed/)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('끝난 반복은 로그를 한 번만 읽는다', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      runs = [repeat(1, { status: 'failed' })]
      renderAt(repeatAt('r1'))
      await screen.findByText(/\[warn\] slow/)

      await vi.advanceTimersByTimeAsync(30_000)

      expect(requests.filter((r) => r.path === '/api/runs/r1/log')).toHaveLength(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('로그가 없으면 오류 문구를 보인다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    logResponse = { code: 'not_found', message: 'This run has no source artifacts.' }
    logStatus = 404
    renderAt(repeatAt('r1'))

    expect(await screen.findByText('This run has no source artifacts.')).toBeInTheDocument()
  })
})

describe('대기 중인 반복의 안내', () => {
  const queuedNote = () => tr('runs.repeatView.liveQueued')
  const REASON =
    'ErrImagePull: failed to pull and unpack image "registry.invalid/agent-studio-runner:missing"'
  const queuedRepeat = () => repeat(1, { status: 'queued', started_at: null, finished_at: null })
  const logReads = (id: string) => requests.filter((r) => r.path === `/api/runs/${id}/log`).length

  it('러너 pod 의 대기 사유를 Raw log 를 열지 않아도 보인다', async () => {
    runs = [queuedRepeat()]
    logResponse = { content: '', source: 'pod', waiting_reason: REASON }
    renderAt(repeatAt('r1'))

    const note = (await screen.findByText(queuedNote())).closest('[role=status]') as HTMLElement
    expect(
      await within(note).findByText(tr('runs.repeatView.podWaiting', { reason: REASON })),
    ).toBeInTheDocument()
    expect(within(note).getByText(trPattern('runs.repeatView.podWaitingNext'))).toBeInTheDocument()
    // The Raw log stays folded: its body is not rendered.
    expect(screen.queryByText(/실행 로그입니다/)).not.toBeInTheDocument()
  })

  it('러너 Job 이 아직 없어 로그가 404 면 안내는 지금 문구 그대로다', async () => {
    runs = [queuedRepeat()]
    logResponse = { code: 'not_found', message: 'This run has no runner job yet.' }
    logStatus = 404
    renderAt(repeatAt('r1'))

    const note = (await screen.findByText(queuedNote())).closest('[role=status]') as HTMLElement
    await waitFor(() => expect(logReads('r1')).toBe(1))
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(note).toHaveTextContent(
      /^queued\s*실행을 기다리고 있습니다\. 10초마다 실행 상태를 확인합니다\.$/,
    )
    expect(screen.queryByText(/This run has no runner job yet/)).not.toBeInTheDocument()
  })

  it('대기 사유가 없으면 안내는 지금 문구 그대로다', async () => {
    runs = [queuedRepeat()]
    logResponse = { content: '' }
    renderAt(repeatAt('r1'))

    const note = (await screen.findByText(queuedNote())).closest('[role=status]') as HTMLElement
    await waitFor(() => expect(logReads('r1')).toBe(1))
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(within(note).queryByText(/러너 pod/)).not.toBeInTheDocument()
  })

  it('도는 반복의 화면은 안내를 위해 로그를 읽지 않는다', async () => {
    renderAt(repeatAt('r3'))

    expect(await screen.findByText(/현재 실행 중입니다/)).toBeInTheDocument()
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(logReads('r3')).toBe(0)
  })
})

describe('받지 못한 문제별 결과', () => {
  it('반복 화면은 결과를 받지 못하면 모든 task 를 Not run 으로, 실패한 문제가 없다고 적지 않는다', async () => {
    unanswered = { 'r1/results': 'failed' }
    renderAt(repeatAt('r1'))

    const status = (await screen.findByRole('heading', { name: 'Problem status' })).closest(
      'section',
    ) as HTMLElement
    expect(
      await within(status).findByText(
        tr('runs.repeatView.problemsFailed', { message: '권한이 없습니다' }),
      ),
    ).toBeInTheDocument()
    const why = screen
      .getByRole('heading', { name: 'Why failed' })
      .closest('section') as HTMLElement
    expect(
      within(why).getByText(tr('runs.repeatView.problemsFailed', { message: '권한이 없습니다' })),
    ).toBeInTheDocument()
    expect(screen.queryByText(tr('runs.repeatView.noFailed'))).not.toBeInTheDocument()
    expect(screen.queryByText(/Not run/)).not.toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'All (–)' })).toBeInTheDocument()
  })

  it('도는 반복의 현황을 받지 못하면 모든 task 를 queued 로 그리지 않고 실패를 적는다', async () => {
    runs = [repeat(1, { status: 'running', resolved: 0, done: 0, finished_at: null })]
    unanswered = { 'r1/progress': 'failed' }
    renderAt(repeatAt('r1'))

    const status = (await screen.findByRole('heading', { name: 'Problem status' })).closest(
      'section',
    ) as HTMLElement
    expect(
      await within(status).findByText(
        tr('runs.repeatView.problemsFailed', { message: '권한이 없습니다' }),
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText('queued')).not.toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'All (–)' })).toBeInTheDocument()
    const score = screen
      .getAllByText('Score')[0]
      .closest('[data-slot=statistic-item]') as HTMLElement
    expect(score).not.toHaveTextContent(/0\/|graded/)
    expect(score).toHaveTextContent('—')
  })

  it('현황을 아직 발행하지 않은 반복(404)은 task 를 queued 로 그리고 실패를 적지 않는다', async () => {
    runs = [repeat(1, { status: 'queued', started_at: null, finished_at: null })]
    const client = renderAt(repeatAt('r1'))

    expect(await screen.findByRole('radio', { name: `All (${TASKS.length})` })).toBeInTheDocument()
    expect(screen.getAllByText('queued').length).toBeGreaterThan(0)
    expect(screen.queryByText(/문제별 결과를 불러오지 못했습니다/)).not.toBeInTheDocument()

    // 폴링이 다시 묻는 동안에도 queued 행을 지우고 불러오는 중으로 돌아가지 않는다.
    unanswered = { 'r1/progress': 'pending' }
    void client.refetchQueries({ queryKey: ['runs', 'r1', 'progress'] })
    await waitFor(() =>
      expect(client.getQueryState(['runs', 'r1', 'progress'])?.fetchStatus).toBe('fetching'),
    )
    expect(screen.getByRole('radio', { name: `All (${TASKS.length})` })).toBeInTheDocument()
  })

  it('도는 연속 점수 반복의 현황을 받지 못하면 Problem status 에 실패를 적고 Score 를 적지 않는다', async () => {
    runs = [
      repeat(1, {
        status: 'running',
        resolved: 0,
        done: 0,
        finished_at: null,
        mean_scored: true,
        scoring: REVIEWBENCH,
      }),
    ]
    unanswered = { 'r1/progress': 'failed' }
    renderAt(repeatAt('r1'))

    const status = (await screen.findByRole('heading', { name: 'Problem status' })).closest(
      'section',
    ) as HTMLElement
    expect(
      await within(status).findByText(
        tr('runs.repeatView.problemsFailed', { message: '권한이 없습니다' }),
      ),
    ).toBeInTheDocument()
    expect(within(status).queryByText(/^Score/)).not.toBeInTheDocument()
    const score = screen
      .getAllByText('Score')[0]
      .closest('[data-slot=statistic-item]') as HTMLElement
    expect(score).not.toHaveTextContent(/graded/)
    expect(score).toHaveTextContent('—')
  })

  it('반복 화면은 결과를 받기 전에 실패한 문제가 없다고 적지 않는다', async () => {
    unanswered = { 'r1/results': 'pending' }
    renderAt(repeatAt('r1'))

    const why = (await screen.findByRole('heading', { name: 'Why failed' })).closest(
      'section',
    ) as HTMLElement
    expect(within(why).getByText(tr('runs.repeatView.problemsLoading'))).toBeInTheDocument()
    expect(screen.queryByText(tr('runs.repeatView.noFailed'))).not.toBeInTheDocument()
  })

  it('문제 × 반복 행렬은 반복 상세를 받기 전에 All (0) 과 해당하는 task 가 없다를 적지 않는다', async () => {
    unanswered = { r1: 'pending' }
    renderAt(ALL)

    const section = (await screen.findByRole('heading', { name: 'Problems × repeats' })).closest(
      'section',
    ) as HTMLElement
    expect(within(section).getByRole('radio', { name: 'All (–)' })).toBeInTheDocument()
    expect(within(section).getByText(tr('runs.repeatView.problemsLoading'))).toBeInTheDocument()
    expect(within(section).queryByText(tr('runs.allView.noTasks'))).not.toBeInTheDocument()
  })

  it('문제 × 반복 행렬은 한 반복의 결과를 받지 못하면 그 칸을 Not run 으로 그리지 않는다', async () => {
    unanswered = { 'r2/results': 'failed' }
    renderAt(ALL)

    const section = (await screen.findByRole('heading', { name: 'Problems × repeats' })).closest(
      'section',
    ) as HTMLElement
    expect(
      await within(section).findByText(
        tr('runs.allView.problemsFailed', { message: '권한이 없습니다' }),
      ),
    ).toBeInTheDocument()
    expect(within(section).getByRole('radio', { name: 'All (–)' })).toBeInTheDocument()
    expect(within(section).queryByRole('link', { name: '#2 not run' })).not.toBeInTheDocument()
  })

  it('문제 × 반복 행렬은 도는 반복의 현황을 받지 못하면 그 칸을 queued 로 그리지 않는다', async () => {
    unanswered = { 'r3/progress': 'failed' }
    renderAt(ALL)

    const section = (await screen.findByRole('heading', { name: 'Problems × repeats' })).closest(
      'section',
    ) as HTMLElement
    expect(
      await within(section).findByText(
        tr('runs.allView.problemsFailed', { message: '권한이 없습니다' }),
      ),
    ).toBeInTheDocument()
    expect(within(section).getByRole('radio', { name: 'All (–)' })).toBeInTheDocument()
    expect(within(section).queryByRole('link', { name: '#3 queued' })).not.toBeInTheDocument()
  })

  it('문제 × 반복 행렬은 도는 반복이 현황을 아직 발행하지 않았으면(404) 실패를 적지 않고 queued 로 그린다', async () => {
    unanswered = { 'r3/progress': 'missing' }
    renderAt(ALL)

    const section = (await screen.findByRole('heading', { name: 'Problems × repeats' })).closest(
      'section',
    ) as HTMLElement
    expect((await within(section).findAllByRole('link', { name: '#3 queued' })).length).toBe(
      TASKS.length,
    )
    expect(within(section).queryByText(/문제별 결과를 불러오지 못했습니다/)).not.toBeInTheDocument()
  })

  it('문제 × 반복 행렬은 받아 둔 상세와 결과가 있으면 다시 읽기가 실패해도 표를 지우지 않는다', async () => {
    const client = renderAt(ALL)
    const section = (await screen.findByRole('heading', { name: 'Problems × repeats' })).closest(
      'section',
    ) as HTMLElement
    const all = await within(section).findByRole('radio', { name: /^All \(\d+\)$/ })
    const label = all.getAttribute('aria-label') ?? all.textContent

    unanswered = { r1: 'failed', 'r1/results': 'failed', 'r2/results': 'failed' }
    await client.refetchQueries()

    await waitFor(() =>
      expect(
        client.getQueryCache().findAll({ predicate: (q) => q.state.status === 'error' }),
      ).not.toHaveLength(0),
    )
    expect(within(section).queryByText(/문제별 결과를 불러오지 못했습니다/)).not.toBeInTheDocument()
    expect(within(section).getByRole('radio', { name: label! })).toBeInTheDocument()
  })
})

describe('반복', () => {
  it('반복 화면의 Stop 은 그 반복이 돌고 있으면 그 반복만 멈춘다', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r3'))

    await user.click(await screen.findByRole('button', { name: 'Stop' }))
    await waitFor(() =>
      expect(requests).toContainEqual(
        expect.objectContaining({ method: 'POST', path: '/api/runs/r3/stop' }),
      ),
    )
    expect(requests.some((r) => r.path.includes('/run-variants/'))).toBe(false)
  })

  it('목록이 도는 중이어도 상세가 끝났으면 머리는 끝난 상태이고 Stop 은 Run 단위다', async () => {
    const user = userEvent.setup()
    details = { r3: { status: 'completed', finished_at: '2026-11-03T01:30:00' } }
    renderAt(repeatAt('r3'))

    expect(await screen.findByText('completed')).toBeInTheDocument()
    await waitFor(() =>
      expect(requests.filter((r) => r.method === 'GET' && r.path === '/api/runs').length).toBe(2),
    )
    await user.click(screen.getByRole('button', { name: 'Stop' }))

    await waitFor(() =>
      expect(requests).toContainEqual(
        expect.objectContaining({ method: 'POST', path: `/api/run-variants/${VARIANT}/stop` }),
      ),
    )
    expect(requests.some((r) => r.path === '/api/runs/r3/stop')).toBe(false)
  })

  it('연속 점수 반복은 reward 를 데이터셋 단위로 적고 Score 가 탭의 값과 같다', async () => {
    runs = [repeat(4, { mean_scored: true, scoring: REVIEWBENCH, reward_sum: 1.5, resolved: 0 })]
    renderAt(repeatAt('r4'))

    const section = (await screen.findByRole('heading', { name: 'Problems' })).closest(
      'section',
    ) as HTMLElement
    await waitFor(() =>
      expect(within(section).getByRole('row', { name: /^fix-git/ })).toHaveTextContent(
        'reward 50.0',
      ),
    )
    const score = screen
      .getAllByText('Score')[0]
      .closest('[data-slot=statistic-item]') as HTMLElement
    expect(score).toHaveTextContent('50.0')
    expect(score).toHaveTextContent('tasks graded')
    expect(screen.getByRole('tab', { name: /#1/ })).toHaveTextContent('50.0')
  })

  it('연속 점수 반복에는 Why failed 와 Problems 표의 Reward, Cause 열이 없다', async () => {
    runs = [repeat(4, { mean_scored: true, scoring: SLDBENCH, reward_sum: 0.6, resolved: 0 })]
    results = {
      r4: TASKS.map((task, index) => ({
        task: `terminal-bench/${task}`,
        trial_name: `${task}__m`,
        reward: [0.91, -0.4, 0.1][index],
        resolved: false,
        exception: false,
        cost: 0.1,
      })),
    }
    renderAt(repeatAt('r4'))

    const section = (await screen.findByRole('heading', { name: 'Problems' })).closest(
      'section',
    ) as HTMLElement
    await waitFor(() => expect(within(section).getAllByRole('row').length).toBeGreaterThan(3))
    const head = within(section)
      .getAllByRole('columnheader')
      .map((cell) => cell.textContent)
    expect(head).not.toContain('Reward')
    expect(head).not.toContain('Cause')
    expect(screen.queryByRole('heading', { name: 'Why failed' })).toBeNull()
    expect(within(section).queryByRole('radio', { name: /^Failed/ })).toBeNull()
    // Problems with lower reward come first, colored in three steps by position within the range
    // (-1 to 1).
    const rows = within(section).getAllByRole('row').slice(1)
    expect(rows[0]).toHaveTextContent('reward -0.40')
    expect(within(rows[0]).getByText('reward -0.40')).toHaveClass('text-crit')
    expect(within(rows[2]).getByText('reward 0.91')).toHaveClass('text-good')
  })

  it('상한이 없는 algotune 반복은 reward 와 Score 를 배수로 적고 1× 를 통과로 칠하지 않는다', async () => {
    runs = [repeat(4, { mean_scored: true, scoring: ALGOTUNE, reward_sum: 4.8, resolved: 0 })]
    results = {
      r4: TASKS.map((task, index) => ({
        task: `terminal-bench/${task}`,
        trial_name: `${task}__m`,
        reward: [1, 2.5, 1.3][index],
        resolved: false,
        exception: false,
        cost: 0.1,
      })),
    }
    renderAt(repeatAt('r4'))

    const section = (await screen.findByRole('heading', { name: 'Problems' })).closest(
      'section',
    ) as HTMLElement
    await waitFor(() => expect(within(section).getByText('reward 2.50×')).toBeInTheDocument())
    expect(within(section).getByText('reward 1.00×')).toHaveClass('text-crit')
    const score = screen
      .getAllByText('Score')[0]
      .closest('[data-slot=statistic-item]') as HTMLElement
    expect(score).toHaveTextContent('1.60×')
  })

  it('끝난 반복의 Stop 은 Run 의 도는 반복 전부를 멈춘다', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r1'))

    await user.click(await screen.findByRole('button', { name: 'Stop' }))
    await waitFor(() =>
      expect(requests).toContainEqual(
        expect.objectContaining({ method: 'POST', path: `/api/run-variants/${VARIANT}/stop` }),
      ),
    )
  })

  it('문제 목록은 실패가 먼저이고 원인과 호출 수를 적으며 행이 문제 화면을 연다', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r1'))

    const section = (await screen.findByRole('heading', { name: 'Problems' })).closest(
      'section',
    ) as HTMLElement
    await waitFor(() => expect(within(section).getAllByRole('row').length).toBeGreaterThan(3))
    const rows = within(section).getAllByRole('row').slice(1)
    expect(rows[0]).toHaveTextContent('mailman')
    expect(rows[0]).toHaveTextContent('wrong fix')
    expect(within(section).getByRole('row', { name: /^fix-git/ })).toHaveTextContent('7')

    await user.click(within(section).getByRole('radio', { name: 'Resolved (2)' }))
    expect(within(section).getAllByRole('row').slice(1)).toHaveLength(2 + 1)
    await user.click(within(section).getByText('chem-rf'))
    expect(
      await screen.findByText(`problem ${EXPERIMENT} ${VARIANT} r1 terminal-bench/chem-rf`),
    ).toBeInTheDocument()
  })

  it('그 문제에서 갈라 간 fork 를 하위 행으로 두고, 원래 문제만 스위치가 숨긴다', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r1'))

    const fork = await screen.findByText(/스텝 4 · 메시지/)
    expect(screen.getByText('Score').closest('[data-slot=statistic-item]')).toHaveTextContent('2/3')
    await user.click(fork)
    expect(await screen.findByText(`fork ${EXPERIMENT} f1`)).toBeInTheDocument()
  })

  it('heat 칸으로 50행 안의 문제를 고르면 행을 펼치지 않고, 밖의 문제를 고르면 전체 행을 펼쳐 그 행을 고른다', async () => {
    const user = userEvent.setup()
    const tasks = Array.from({ length: 60 }, (_, i) => `t${String(i).padStart(2, '0')}`)
    results = {
      r1: tasks.map((task) => ({
        task: `terminal-bench/${task}`,
        trial_name: `${task}__a`,
        reward: 1,
        resolved: true,
        exception: false,
        cost: 0.1,
      })),
    }
    runs = [repeat(1, { task_names: tasks, resolved: 60, done: 60 })]
    renderAt(repeatAt('r1'))

    await user.click(await screen.findByRole('button', { name: 't05 resolved' }))
    expect(await screen.findByRole('button', { name: 'Show all 60' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 't59 resolved' }))

    expect(await screen.findByRole('button', { name: 'Show first 50' })).toBeInTheDocument()
    expect(document.getElementById('pr-59')).not.toBeNull()
  })

  it('원래 문제만을 켜면 fork 하위 행이 빠진다', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r1'))

    await screen.findByText(/스텝 4/)
    await user.click(screen.getByRole('switch', { name: tr('runs.repeatView.originalOnly') }))
    expect(screen.queryByText(/스텝 4/)).not.toBeInTheDocument()
  })

  it('도는 반복은 현황으로 줄을 채우고 아직 차례가 오지 않은 task 를 queued 로 둔다', async () => {
    renderAt(repeatAt('r3'))

    expect(await screen.findByText(tr('runs.repeatView.liveRunning'))).toBeInTheDocument()
    const section = screen
      .getByRole('heading', { name: 'Problems' })
      .closest('section') as HTMLElement
    await waitFor(() =>
      expect(within(section).getByRole('row', { name: /^chem-rf/ })).toHaveTextContent('queued'),
    )
    expect(within(section).getByRole('row', { name: /^mailman/ })).toHaveTextContent('running')
    expect(requests.some((r) => r.path === '/api/runs/r3/results')).toBe(false)
  })

  it('실패한 반복은 로그를 펼친 채로 열고 실패 알림을 띄운다', async () => {
    runs = [repeat(1, { status: 'failed' })]
    renderAt(repeatAt('r1'))

    expect(await screen.findByText(tr('runs.repeatView.failedTitle'))).toBeInTheDocument()
    expect(await screen.findByText(/\[harbor\] log line/)).toBeInTheDocument()
  })

  it('Why failed 막대를 누르면 문제 목록을 그 원인으로 거른다', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r2'))

    const why = (await screen.findByRole('heading', { name: 'Why failed' })).closest(
      'section',
    ) as HTMLElement
    await user.click(await within(why).findByRole('button', { name: /원인 미분류/ }))
    const section = screen
      .getByRole('heading', { name: 'Problems' })
      .closest('section') as HTMLElement
    expect(within(section).getByRole('radio', { name: /Failed/ })).toHaveAttribute(
      'data-state',
      'on',
    )
    expect(within(section).getAllByRole('row').slice(1)).toHaveLength(2)
  })

  it('keeps only unclassified failures in English and after the language changes', async () => {
    causes = { r2: { 'terminal-bench/fix-git': 'wrong_fix' } }
    const user = userEvent.setup()
    renderAt(repeatAt('r2'))

    const why = (await screen.findByRole('heading', { name: 'Why failed' })).closest(
      'section',
    ) as HTMLElement
    await user.click(await within(why).findByRole('button', { name: /원인 미분류/ }))
    const section = screen
      .getByRole('heading', { name: 'Problems' })
      .closest('section') as HTMLElement
    const rows = () => within(section).getAllByRole('row').slice(1)
    expect(rows()).toHaveLength(1)
    expect(rows()[0]).toHaveTextContent('mailman')

    await act(() => i18n.changeLanguage('en'))
    expect(screen.getByLabelText('Search')).toHaveValue('Cause not classified')
    expect(rows()).toHaveLength(1)
    expect(rows()[0]).toHaveTextContent('mailman')

    await user.click(within(why).getByRole('button', { name: /Cause not classified/ }))
    expect(rows()).toHaveLength(1)
    expect(rows()[0]).toHaveTextContent('mailman')
  })

  it('searches the other language label as text, not as the unclassified filter', async () => {
    const user = userEvent.setup()
    renderAt(repeatAt('r2'))

    await user.type(
      await screen.findByLabelText(tr('runs.repeatView.searchLabel')),
      'cause not classified',
    )
    const section = screen
      .getByRole('heading', { name: 'Problems' })
      .closest('section') as HTMLElement
    expect(within(section).queryByText(/mailman/)).toBeNull()
    expect(within(section).queryByText(/fix-git/)).toBeNull()
  })
})

describe('결과를 남기지 못하고 끝난 반복의 Why failed', () => {
  const noFailed = () => tr('runs.repeatView.noFailed')
  const ENDED = /러너가 결과를 남기지 못하고 끝났습니다/
  const START_ERROR =
    'StartError (exit code 128): failed to create containerd task: exec: "/entrypoint.sh": stat /entrypoint.sh: no such file or directory'

  async function whyFailed() {
    return (await screen.findByRole('heading', { name: 'Why failed' })).closest(
      'section',
    ) as HTMLElement
  }

  beforeEach(() => {
    runs = [repeat(1, { status: 'failed', resolved: 0, done: 0 })]
    results = {}
  })

  it('러너 pod 에서 남긴 로그가 있으면 끝난 사유와 마지막 줄을 보인다', async () => {
    logResponse = {
      content:
        '[harbor-runner 00:31:21] checking the results volume\n[harbor-runner 00:31:21] GCS_SPAN_PREFIX: cannot write to file:///var/lib/agent-studio/runs/spans, not starting harbor\n',
      source: 'kept',
      exit_reason: 'Error (exit code 1)',
    }
    renderAt(repeatAt('r1'))

    const why = await whyFailed()
    expect(await within(why).findByText(ENDED)).toBeInTheDocument()
    expect(within(why).getByText('Error (exit code 1)')).toBeInTheDocument()
    expect(within(why).getByText(/not starting harbor/)).toBeInTheDocument()
    expect(within(why).queryByText(/checking the results volume/)).not.toBeInTheDocument()
    expect(within(why).queryByText(noFailed())).not.toBeInTheDocument()
  })

  it('컨테이너가 시작하지 못하고 끝났으면 그 종료 메시지를 보인다', async () => {
    logResponse = { content: '', source: 'kept', exit_reason: START_ERROR }
    renderAt(repeatAt('r1'))

    const why = await whyFailed()
    expect(await within(why).findByText(START_ERROR)).toBeInTheDocument()
    expect(within(why).getByText(ENDED)).toBeInTheDocument()
    expect(within(why).queryByText(noFailed())).not.toBeInTheDocument()
  })

  it('러너 Job 이 남아 있어 pod 에서 읽은 끝난 사유도 보인다', async () => {
    logResponse = { content: '', source: 'pod', exit_reason: START_ERROR }
    renderAt(repeatAt('r1'))

    const why = await whyFailed()
    expect(await within(why).findByText(START_ERROR)).toBeInTheDocument()
    expect(within(why).getByText(ENDED)).toBeInTheDocument()
    expect(within(why).queryByText(noFailed())).not.toBeInTheDocument()
  })

  it('문제별 결과를 받지 못해도 러너 pod 에서 남긴 사유를 그 자리에 보인다', async () => {
    // A run whose runner left no results answers 404 to the results read as well.
    unanswered = { 'r1/results': 'missing' }
    logResponse = { content: '', source: 'kept', exit_reason: START_ERROR }
    renderAt(repeatAt('r1'))

    const why = await whyFailed()
    expect(await within(why).findByText(START_ERROR)).toBeInTheDocument()
    expect(within(why).getByText(ENDED)).toBeInTheDocument()
    expect(within(why).queryByText(/문제별 결과를 불러오지 못했습니다/)).not.toBeInTheDocument()
  })

  it.each([
    [
      '저장된 로그 파일만 있으면',
      { content: '[harbor] done\n', source: 'stored' },
      200,
      /\[harbor\] done/,
    ],
    [
      '로그가 없으면',
      { code: 'not_found', message: 'This run has no source artifacts.' },
      404,
      /This run has no source artifacts\./,
    ],
  ])('%s 지금 문구 그대로다', async (_, response, status, shown) => {
    logResponse = response
    logStatus = status
    renderAt(repeatAt('r1'))

    // The open Raw log shows the same answer Why failed reads, so both have it by now.
    expect(await screen.findByText(shown)).toBeInTheDocument()
    const why = await whyFailed()
    expect(within(why).getByText(noFailed())).toBeInTheDocument()
    expect(within(why).queryByText(ENDED)).not.toBeInTheDocument()
  })
})

describe('Table export', () => {
  // Any export button: its name says which tasks the file gets.
  const EXPORT = /^Export .* as Excel \(\.xlsx\)$/
  const zone = encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)

  function stubSave() {
    // jsdom has neither function.
    URL.createObjectURL = () => 'blob:x'
    URL.revokeObjectURL = () => {}
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  }

  function sectionOf(heading: string) {
    return screen.getByRole('heading', { name: heading }).closest('section') as HTMLElement
  }

  // The button sits in the title row of the table it exports.
  function expectInTitleRow(button: HTMLElement, heading: string) {
    const row = screen.getByRole('heading', { name: heading }).parentElement!.parentElement
    expect(row).toContainElement(button)
  }

  it('the button after the Task filter exports the rows of the chosen filter', async () => {
    const user = userEvent.setup()
    stubSave()
    renderAt(ALL)

    await screen.findByRole('heading', { name: 'Problems × repeats' })
    const section = sectionOf('Problems × repeats')
    await user.click(await within(section).findByRole('radio', { name: /^Flaky/ }))
    const button = within(section).getByRole('button', { name: EXPORT })
    expect(button).toHaveTextContent('Export')
    expectInTitleRow(button, 'Problems × repeats')
    expect(button.previousElementSibling).toBe(
      within(section).getByRole('radiogroup', { name: 'Task filter' }),
    )
    await user.click(button)

    // The Repeats sheet of the file writes Started in the viewer's time zone.
    await waitFor(() =>
      expect(exports).toEqual([
        `/api/run-variants/${VARIANT}/problems.xlsx?task_filter=flaky&tz=${zone}`,
      ]),
    )
  })

  it('the button name and tooltip say the chosen tab and how many tasks the file gets', async () => {
    const user = userEvent.setup()
    renderAt(ALL)

    await screen.findByRole('heading', { name: 'Problems × repeats' })
    const section = sectionOf('Problems × repeats')
    // Wait until every repeat's results are in and the tab counts are final.
    await waitFor(() =>
      expect(
        within(section)
          .getAllByRole('radio')
          .map((tab) => tab.textContent),
      ).toEqual(['All (3)', 'Flaky (1)', 'Always failed (1)', 'Always solved (1)']),
    )
    const named = async (name: string) => {
      const button = await within(section).findByRole('button', { name })
      expect(button).toHaveAttribute('title', name)
      return button
    }

    const button = await named('Export all 3 tasks as Excel (.xlsx)')
    // The label stays Export; below sm only the icon shows, and the name stays on the button.
    expect(within(button).getByText('Export')).toHaveClass('max-sm:hidden')
    await user.click(within(section).getByRole('radio', { name: 'Flaky (1)' }))
    await named('Export the 1 flaky task as Excel (.xlsx)')
    await user.click(within(section).getByRole('radio', { name: 'Always solved (1)' }))
    await named('Export the 1 always solved task as Excel (.xlsx)')
  })

  it('the Repeats table has no button of its own: its sheet comes in the same file', async () => {
    renderAt(ALL)

    await screen.findByRole('heading', { name: 'Problems × repeats' })
    expect(screen.getAllByRole('button', { name: EXPORT })).toHaveLength(1)
    expect(
      within(sectionOf('Repeats')).queryByRole('button', { name: EXPORT }),
    ).not.toBeInTheDocument()
  })

  it('a Run with continuous scores exports Problems × repeats without a Task filter', async () => {
    const user = userEvent.setup()
    stubSave()
    runs = [repeat(4, { mean_scored: true, scoring: REVIEWBENCH, reward_sum: 1.5, resolved: 0 })]
    renderAt(ALL)

    await screen.findByRole('heading', { name: 'Problems × repeats' })
    const section = sectionOf('Problems × repeats')
    expect(within(section).queryByRole('radio')).not.toBeInTheDocument()
    const button = within(section).getByRole('button', { name: /^Export all \d+ tasks as Excel/ })
    expectInTitleRow(button, 'Problems × repeats')
    await user.click(button)

    await waitFor(() =>
      expect(exports).toEqual([`/api/run-variants/${VARIANT}/problems.xlsx?tz=${zone}`]),
    )
  })

  it('a failed export opens the download error dialog', async () => {
    const user = userEvent.setup()
    stubSave()
    renderAt(ALL)
    const fetch = vi.mocked(globalThis.fetch)
    const answer = fetch.getMockImplementation()!
    fetch.mockImplementation(async (input, init) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      if (request.url.includes('.xlsx')) return json({ message: 'Export failed.' }, 500)
      return answer(input, init)
    })

    await screen.findByRole('heading', { name: 'Problems × repeats' })
    await user.click(within(sectionOf('Problems × repeats')).getByRole('button', { name: EXPORT }))

    // The same dialog as the run data download, with the request id to look up in the logs.
    expect(await screen.findByRole('dialog')).toHaveTextContent('request id')
  })

  it('Problems × repeats has no export button before a repeat finishes', async () => {
    runs = [repeat(1, { status: 'queued', started_at: null, finished_at: null })]
    renderAt(ALL)

    await screen.findByText(tr('runs.allView.noFinished'))
    expect(screen.queryByRole('button', { name: EXPORT })).not.toBeInTheDocument()
  })

  it('a repeat tab has no export button', async () => {
    renderAt(repeatAt('r1'))

    await screen.findByRole('heading', { name: 'Problems' })
    expect(screen.queryByRole('button', { name: EXPORT })).not.toBeInTheDocument()
  })
})
