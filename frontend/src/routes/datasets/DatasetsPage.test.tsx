import { QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { DatasetsPage } from '@/routes/datasets/DatasetsPage'
import type { RunDetail } from '@/api/queries/runs'
import { createTestQueryClient } from '@/test/queryClient'
import { makeRepeats } from '@/test/runs'
import { chooseOption } from '@/test/select'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trPattern, trText } from '@/test/tr'

const SCORING = { metric: 'accuracy', unit: '%', reward_min: 0, reward_max: 1 }

function dataset(over: Record<string, unknown>) {
  return {
    name: 'terminal-bench',
    version: '2.0',
    task_count: 3,
    source: 'registry',
    runnable: true,
    unrunnable_reason: null,
    unrunnable_code: null,
    unrunnable_task_count: 0,
    latest_version: '2.0',
    registry_description: 'registry description',
    title: 'Terminal-Bench 2.0',
    description: '',
    recommended_use: '',
    note: '',
    published: true,
    published_by: 'admin@example.com',
    published_at: '2026-09-10T00:00:00',
    takes_verifier_model: false,
    scoring: SCORING,
    scoring_method: null,
    ...over,
  }
}

const TB = dataset({})
// The card's accessible name is the fixture's title.
const TB_TITLE = TB.title
const HIDDEN = dataset({ name: 'aider-polyglot', version: '1.0', title: '', published: false })
const DS1000 = dataset({
  name: 'ds-1000',
  version: 'head',
  title: '',
  published: false,
  runnable: false,
  unrunnable_reason: 'This dataset cannot run in this environment. Choose another dataset.',
  unrunnable_code: 'image_missing',
  note: '검토 전',
})

const env = {
  verifier_network_mode: 'public',
  agent_timeout_sec: 3600,
  verifier_timeout_sec: 600,
  build_timeout_sec: null,
  cpus: 2,
  memory_mb: 2048,
  storage_mb: 10240,
  verifier_environment_mode: null,
  artifacts: null,
}

const TASKS = [
  {
    name: 'fix-git',
    difficulty: 'easy',
    category: 'debugging',
    network_mode: 'public',
    environment: env,
  },
  {
    name: 'mailman',
    difficulty: 'medium',
    category: 'sysadmin',
    network_mode: 'no-network',
    environment: env,
  },
  {
    name: 'regex-log',
    difficulty: 'hard',
    category: 'debugging',
    network_mode: 'public',
    environment: env,
  },
]

const solve = (avg: number, min: number, max: number) => ({ avg, min, max, count: 2 })

const BEST = {
  id: 'r1',
  experiment_id: 'x1',
  variant_id: 'v1',
  run_name: 'hj-harness',
  model: 'solar-pro4',
  started_at: '2026-09-20T04:35:00',
  score: 0.62,
  task_count: 2,
  done: 2,
  task_set_id: null,
  task_set_name: 'agent-hackathon-easy',
}

const STATS = {
  tasks: [
    {
      task: 'fix-git',
      attempts: 4,
      solved: 3,
      solve_time: solve(100, 60, 200),
      solve_cost: solve(0.05, 0.01, 0.1),
      fastest: null,
      cheapest: null,
    },
    {
      task: 'mailman',
      attempts: 4,
      solved: 1,
      solve_time: solve(3900, 3700, 4100),
      solve_cost: solve(0.5, 0.4, 0.6),
      fastest: null,
      cheapest: null,
    },
  ],
  best: null,
  avg_cost_per_task: null,
  cost_trials: 0,
  cost_models: 0,
  avg_seconds_per_task: null,
  duration_runs: 0,
  concurrency: [],
}

const TASK_RUNS = [
  {
    id: 'r1',
    experiment_id: 'x1',
    variant_id: 'v1',
    run_id: 'run-1',
    run_name: 'hj-harness #3',
    started_at: '2026-09-20T04:35:00',
    trial_name: 'fix-git__a',
    result: 'resolved',
  },
]

function taskSet(over: Record<string, unknown>) {
  return {
    id: 'aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa',
    name: 'agent-hackathon-easy',
    description: '해커톤 easy 세트',
    dataset: 'terminal-bench',
    dataset_version: '2.0',
    task_count: 2,
    locked: true,
    archived: false,
    published: true,
    run_count: 3,
    experiments: [],
    creator: 'User',
    created_at: '2026-08-06T00:00:00',
    takes_verifier_model: false,
    takes_reward_check: false,
    task_names: ['fix-git', 'mailman'],
    ...over,
  }
}

const LOCKED = taskSet({})
const DRAFT = taskSet({
  id: 'bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb',
  name: 'agent-hackathon-medium',
  locked: false,
  run_count: 0,
  task_count: 1,
  task_names: ['regex-log'],
})
const COPY = taskSet({
  id: 'cccccccc-3333-4333-8333-cccccccccccc',
  name: 'agent-hackathon-easy-copy',
})

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

type Sent = { method: string; path: string; body: unknown }

/** Mimic only the paths this screen calls; unknown requests throw visibly. */
function stubApi({
  admin = false,
  sets = [LOCKED, DRAFT],
  runs = [],
  taskRuns = TASK_RUNS,
  hold = {},
  stats = STATS,
  datasets = [TB, HIDDEN, DS1000],
  accountNames = [],
}: {
  admin?: boolean
  sets?: unknown[]
  runs?: RunDetail[]
  taskRuns?: unknown[]
  /** GETs to these paths never answer ('pending') or fail with 403 ('failed'). */
  hold?: Record<string, 'pending' | 'failed'>
  stats?: unknown
  datasets?: ReturnType<typeof dataset>[]
  accountNames?: { email: string; account_name: string }[]
} = {}) {
  const sent: Sent[] = []
  // A created taskset navigates to its page and is read again.
  let created: unknown = null
  const all = datasets
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      const url = new URL(request.url)
      const path = decodeURIComponent(url.pathname)
      const method = request.method
      if (method !== 'GET') {
        const text = await request.text()
        sent.push({ method, path, body: text ? JSON.parse(text) : null })
      }
      if (method === 'GET' && hold[path] === 'pending') return new Promise<Response>(() => {})
      if (method === 'GET' && hold[path] === 'failed')
        return json({ code: 'forbidden', message: 'no access' }, 403)
      if (path === '/api/auth/me')
        return json({ ...SIGNED_IN_ME, role: admin ? 'admin' : 'member' })
      if (path === '/api/users/account-names') return json(accountNames)
      if (path === '/api/datasets/best')
        return json([{ name: 'terminal-bench', version: '2.0', best: BEST }])
      if (path === '/api/datasets/task-summaries')
        return json([
          {
            name: 'terminal-bench',
            version: '2.0',
            easy: 1,
            medium: 1,
            hard: 1,
            categories: [
              { name: 'debugging', count: 2 },
              { name: 'sysadmin', count: 1 },
            ],
          },
        ])
      if (path === '/api/datasets')
        return json(url.searchParams.get('all') ? all : all.filter((d) => d.published))
      if (path === '/api/datasets/terminal-bench/2.0/tasks') return json(TASKS)
      if (path === '/api/datasets/terminal-bench/2.0/stats') return json(stats)
      if (path === '/api/runs') return json(runs)
      if (path === '/api/datasets/terminal-bench/2.0/task-runs') return json(taskRuns)
      if (path.startsWith('/api/datasets/') && path.endsWith('/tasks')) return json([])
      if (path.startsWith('/api/datasets/') && path.endsWith('/stats'))
        return json({ ...STATS, tasks: [] })
      if (path === '/api/tasks')
        return json({
          dataset: 'terminal-bench',
          version: '2.0',
          name: url.searchParams.get('task'),
          git_url: 'https://github.com/laude-institute/terminal-bench-2',
          git_commit_id: '69671fb',
          path: url.searchParams.get('task'),
          instruction: `${url.searchParams.get('task')} 를 고쳐라.`,
          fail_to_pass: null,
          pass_to_pass: null,
          solution: null,
          solution_format: null,
          task_toml: '[agent]\ntimeout_sec = 3600\n',
        })
      if (path === '/api/task-sets' && method === 'GET') return json(sets)
      if (path === '/api/task-sets' && method === 'POST') {
        const body = sent.at(-1)!.body as Record<string, unknown>
        created = taskSet({ ...body, id: 'new-set', run_count: 0, locked: false })
        return json(created, 201)
      }
      if (created && path === '/api/task-sets/new-set') return json(created)
      const set = (sets as { id: string }[]).find((s) => path === `/api/task-sets/${s.id}`)
      if (set) return json(set)
      if (path === '/api/experiments' && method === 'GET') return json([])
      if (path === '/api/experiments' && method === 'POST')
        return json({
          id: 'x-new',
          name: 'try',
          description: '',
          notify: true,
          slack_channel: null,
        })
      throw new Error(`stub 되지 않은 요청: ${method} ${path}`)
    }),
  )
  return sent
}

function Where() {
  const location = useLocation()
  return <p data-testid="where">{location.pathname + location.search}</p>
}

function renderPage(entry = '/datasets') {
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/datasets" element={<DatasetsPage />} />
          <Route path="/experiments/:id" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const DETAIL = '/datasets?dataset=terminal-bench&version=2.0'

describe('Datasets 목록', () => {
  it('사용자는 공개 dataset 카드만 보고 범위 전환과 표가 없다', async () => {
    stubApi()
    renderPage()

    expect(await screen.findByRole('link', { name: 'Terminal-Bench 2.0' })).toBeInTheDocument()
    expect(screen.queryByText('aider-polyglot')).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /All registry/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    // Best gets the aggregate at once instead of calling it per version.
    const card = screen.getByRole('link', { name: 'Terminal-Bench 2.0' })
    expect(await within(card).findByText('62%')).toBeInTheDocument()
    expect(within(card).getByText('2/3')).toBeInTheDocument()
    const paths = vi
      .mocked(globalThis.fetch)
      .mock.calls.map(([input]) => new URL((input as Request).url).pathname)
    expect(paths.filter((path) => path === '/api/datasets/best')).toHaveLength(1)
    expect(paths.some((path) => path.endsWith('/stats'))).toBe(false)
    // Cards get the summary of published versions at once instead of calling each version's tasks.
    expect(paths.some((path) => path.endsWith('/tasks'))).toBe(false)
    expect(within(card).getByText('easy 1 · medium 1 · hard 1')).toBeInTheDocument()
    expect(within(card).getByText('debugging')).toBeInTheDocument()
  })

  it('카드 머리의 판본은 제목이 길어져도 줄지 않고 전체 값을 툴팁으로 보인다', async () => {
    stubApi()
    renderPage()

    const card = await screen.findByRole('link', { name: 'Terminal-Bench 2.0' })
    const version = within(card).getByTitle('2.0')
    expect(version).toHaveTextContent('2.0')
    // 제목이 두 줄로 길어지면 줄어드는 쪽은 제목이어야 판본이 `2…` 로 잘리지 않는다.
    expect(version.parentElement).toHaveClass('shrink-0')
    expect(within(card).getByRole('heading', { level: 3 })).toHaveClass('min-w-0')
  })

  it('관리자는 Published 와 All registry 표를 보고 실행할 수 없는 항목에 칩이 붙는다', async () => {
    const user = userEvent.setup()
    stubApi({ admin: true })
    renderPage()

    expect(await screen.findByRole('radio', { name: 'Published (1)' })).toBeInTheDocument()
    expect(screen.queryByText('aider-polyglot')).not.toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: 'All registry (3)' }))

    const table = screen.getByRole('table')
    expect(within(table).getByRole('columnheader', { name: 'Note' })).toBeInTheDocument()
    expect(within(table).getAllByText('aider-polyglot').length).toBeGreaterThan(0)
    expect(within(table).getByText(tr('datasets.list.notRunnable'))).toBeInTheDocument()
    expect(within(table).getByText('검토 전')).toBeInTheDocument()
  })

  it('shows the image-missing reason on the chip of a dataset this install cannot run', async () => {
    const user = userEvent.setup()
    const lawbench = dataset({
      name: 'lawbench',
      version: '1.0',
      title: '',
      runnable: false,
      unrunnable_reason: 'Sentence the server sent',
      unrunnable_code: 'image_missing',
      // Only the All registry table lists it.
      published: false,
    })
    stubApi({ admin: true, datasets: [TB, lawbench] })
    renderPage()

    // The Scope switch: Published, then All registry.
    const [, allRegistry] = await screen.findAllByRole('radio')
    await user.click(allRegistry)
    const table = await screen.findByRole('table')
    await user.hover(await within(table).findByText(tr('datasets.list.notRunnable')))

    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      tr('datasets.list.unrunnableImageMissing'),
    )
  })

  it('marks a dataset where only some problems can run, with how many cannot', async () => {
    const user = userEvent.setup()
    stubApi({ datasets: [dataset({ unrunnable_task_count: 3 })] })
    renderPage()

    const card = await screen.findByRole('link', { name: TB_TITLE })
    await user.hover(within(card).getByText(tr('datasets.list.partlyRunnable')))

    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      tr('datasets.list.partlyRunnableTip', { count: 3 }),
    )
  })

  it('shows no partly runnable mark when every problem can run', async () => {
    stubApi()
    renderPage()

    const card = await screen.findByRole('link', { name: TB_TITLE })
    expect(within(card).queryByText(tr('datasets.list.partlyRunnable'))).not.toBeInTheDocument()
  })
})

describe('dataset 상세', () => {
  beforeEach(() => {
    vi.unstubAllGlobals()
  })

  it('사용자에게는 Manage 탭과 New taskset 이 없고 관리자에게는 있다', async () => {
    stubApi()
    renderPage(DETAIL)
    expect(await screen.findByRole('button', { name: 'Use in New Experiment' })).toBeEnabled()
    expect(screen.queryByRole('tab', { name: 'Manage' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /New taskset/ })).not.toBeInTheDocument()
  })

  it('Usage 탭의 최근 Run 은 Run 이름 뒤에 반복 번호를 한 번 붙인다', async () => {
    stubApi({ runs: makeRepeats(2, { run_id: 'hj', run_name: '야간 회귀' }) })
    renderPage(`${DETAIL}&tab=usage`)

    const latest = await screen.findByTitle('야간 회귀 #2')
    expect(screen.getByTitle('야간 회귀 #1')).toBeInTheDocument()
    expect(latest).toHaveTextContent(/^야간 회귀#2$/)
    // Even when a long name is truncated with an ellipsis, the repeat number stays visible outside
    // the truncated cell
    expect(within(latest).getByText('야간 회귀')).toHaveClass('truncate')
    expect(within(latest).getByText('#2')).not.toHaveClass('truncate')
  })

  it('Usage 탭은 이름 없는 반복에도 run_id 뒤에 반복 번호를 한 번 붙인다', async () => {
    stubApi({ runs: makeRepeats(2, { run_id: 'hj' }) })
    renderPage(`${DETAIL}&tab=usage`)

    const latest = await screen.findByTitle('hj-2 #2')
    expect(latest).toHaveTextContent(/^hj-2#2$/)
  })

  it('task 상세의 Recent runs 는 Run 이름 뒤에 반복 번호를 한 번 붙인다', async () => {
    const user = userEvent.setup()
    const runs = makeRepeats(2, { run_id: 'hj', run_name: '야간 회귀', experiment_id: 'x1' })
    const second = runs[1]
    stubApi({
      runs,
      taskRuns: [
        {
          ...TASK_RUNS[0],
          id: second.id,
          variant_id: second.variant_id,
          run_id: second.run_id,
          run_name: second.run_name,
        },
      ],
    })
    renderPage(`${DETAIL}&tab=tasks`)

    await user.click(await screen.findByText('fix-git'))
    const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
    expect(await within(sheet).findByText('야간 회귀 #2')).toBeInTheDocument()
  })

  it('task 상세의 Problem 링크는 수정키를 누르거나 가운데 버튼으로 누르면 브라우저에 맡겨 새 탭에 연다', async () => {
    const user = userEvent.setup()
    const fastest = {
      id: 'r2',
      experiment_id: 'x1',
      variant_id: 'v2',
      run_name: 'fast-run',
      trial_name: 'fix-git__b',
    }
    stubApi({
      stats: { ...STATS, tasks: [{ ...STATS.tasks[0], fastest }, STATS.tasks[1]] },
    })
    renderPage(`${DETAIL}&tab=tasks`)

    await user.click(await screen.findByText('fix-git'))
    const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
    const links = [
      (await within(sheet).findByText('hj-harness #3')).closest('a')!,
      (await within(sheet).findByText('fast-run')).closest('a')!,
    ]
    for (const link of links) {
      // false 면 화면이 기본 동작을 막고 현재 탭을 옮긴 것이다.
      expect(fireEvent.click(link, { ctrlKey: true })).toBe(true)
      expect(fireEvent.click(link, { metaKey: true })).toBe(true)
      expect(fireEvent.click(link, { button: 1 })).toBe(true)
    }
    expect(screen.getByRole('dialog', { name: 'Task fix-git' })).toBeInTheDocument()
  })

  it('관리자는 Manage 탭과 New taskset 을 본다', async () => {
    stubApi({ admin: true })
    renderPage(DETAIL)
    expect(await screen.findByRole('tab', { name: 'Manage' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /New taskset/ })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Use in New Experiment' })).not.toBeInTheDocument()
  })

  it('Tasks 의 Solve 칸은 평균과 최소 – 최대 두 줄이고 Longest solve time 으로 정렬한다', async () => {
    stubApi()
    renderPage(`${DETAIL}&tab=tasks`)

    const table = await screen.findByRole('table')
    await within(table).findByText('fix-git')
    expect(within(table).getAllByText('avg · min – max')).toHaveLength(2)
    const mailman = within(table).getByText('mailman').closest('tr')!
    expect(within(mailman).getByText('1h 05m')).toBeInTheDocument()
    expect(within(mailman).getByText('1h 01m – 1h 08m')).toBeInTheDocument()
    expect(within(mailman).getByText('$0.500')).toBeInTheDocument()
    const regex = within(table).getByText('regex-log').closest('tr')!
    expect(within(regex).getAllByTitle(tr('datasets.format.noSolve'))).toHaveLength(2)

    await chooseOption('Sort', 'Longest solve time')
    const names = within(table)
      .getAllByRole('row')
      .slice(1)
      .map((row) => row.querySelector('td')?.textContent)
    expect(names).toEqual(['mailman', 'fix-git', 'regex-log'])
  })

  it('task 상세는 오른쪽에 열리고 ↑↓ 로 보이는 순서의 다음 task 를, Esc 로 닫는다', async () => {
    const user = userEvent.setup()
    stubApi()
    renderPage(`${DETAIL}&tab=tasks`)

    await user.click(await screen.findByText('fix-git'))
    const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
    expect(await within(sheet).findByText('fix-git 를 고쳐라.')).toBeInTheDocument()
    expect(
      within(sheet).getByText('Agent 1h · Verifier 10m · 2 CPU · 2 GB · 10 GB'),
    ).toBeInTheDocument()
    // Recent runs draws the result the server decided from the run record.
    expect(await within(sheet).findByLabelText('Resolved')).toHaveTextContent('✓')
    expect(within(sheet).getByText('hj-harness #3')).toBeInTheDocument()
    // While open, the table collapses the Category and Solve columns.
    expect(screen.queryByRole('columnheader', { name: /Solve cost/ })).not.toBeInTheDocument()

    await user.keyboard('{ArrowDown}')
    expect(await screen.findByRole('dialog', { name: 'Task mailman' })).toBeInTheDocument()
    await user.keyboard('{ArrowUp}')
    expect(await screen.findByRole('dialog', { name: 'Task fix-git' })).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  describe('task 상세 너비 손잡이', () => {
    // jsdom 은 배치를 하지 않아 창 너비가 0 이다. 스크롤바를 뺀 창 너비를 정해 둔다.
    const setViewport = (px: number) =>
      Object.defineProperty(document.documentElement, 'clientWidth', {
        value: px,
        configurable: true,
      })
    afterEach(() => {
      delete (document.documentElement as { clientWidth?: number }).clientWidth
    })

    async function openSheet() {
      stubApi()
      renderPage(`${DETAIL}&tab=tasks`)
      await userEvent.click(await screen.findByText('fix-git'))
      const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
      const handle = within(sheet).getByRole('separator', { name: tr('datasets.taskSheet.resize') })
      // jsdom 에는 setPointerCapture 가 없다.
      handle.setPointerCapture = vi.fn()
      return { sheet, handle }
    }

    it('왼쪽 손잡이로 넓히고 두 번 누르거나 Home 으로 기본 너비로 되돌린다', async () => {
      const user = userEvent.setup()
      setViewport(1024)
      const { sheet, handle } = await openSheet()
      // 넓히기 전에는 화면 폭에 따른 기본 너비를 class 로 둔다.
      expect(sheet.style.getPropertyValue('--sheet-w')).toBe('')

      handle.focus()
      await user.keyboard('{ArrowLeft}')
      expect(sheet.style.getPropertyValue('--sheet-w')).toBe('452px')
      // ←→ 는 패널 너비를 바꾸고 다른 task 로 넘어가지 않는다.
      expect(screen.getByRole('dialog', { name: 'Task fix-git' })).toBe(sheet)

      await user.dblClick(handle)
      expect(sheet.style.getPropertyValue('--sheet-w')).toBe('')
      await user.keyboard('{ArrowLeft}')
      await user.keyboard('{Home}')
      expect(sheet.style.getPropertyValue('--sheet-w')).toBe('')
    })

    it('너비는 창 너비를 넘지 않고, 창을 줄인 뒤 → 한 번에 줄어든다', async () => {
      const user = userEvent.setup()
      setViewport(1024)
      const { sheet, handle } = await openSheet()
      handle.focus()
      for (let i = 0; i < 15; i++) await user.keyboard('{Shift>}{ArrowLeft}{/Shift}')
      expect(sheet.style.getPropertyValue('--sheet-w')).toBe('960px')

      setViewport(800)
      await user.keyboard('{ArrowRight}')
      expect(sheet.style.getPropertyValue('--sheet-w')).toBe('788px')
      expect(handle).toHaveAttribute('aria-valuenow', '788')
    })

    it('끄는 중에 Esc 로 닫아도 페이지의 글자 선택이 풀린다', async () => {
      const user = userEvent.setup()
      setViewport(1024)
      const { handle } = await openSheet()
      fireEvent.pointerDown(handle, { pointerId: 1 })
      expect(document.body.style.userSelect).toBe('none')
      await user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      expect(document.body.style.userSelect).toBe('')
    })

    it('가운데 버튼은 끌지 않고, 두 번째 손가락을 떼도 처음 끌던 손가락으로 계속 넓힌다', async () => {
      setViewport(1024)
      const { sheet, handle } = await openSheet()
      fireEvent.pointerDown(handle, { pointerId: 3, button: 1 })
      expect(document.body.style.userSelect).toBe('')
      fireEvent.pointerDown(handle, { pointerId: 1 })
      fireEvent.pointerDown(handle, { pointerId: 2 })
      fireEvent.pointerUp(handle, { pointerId: 2 })
      fireEvent.pointerMove(handle, { pointerId: 1, clientX: 324 })
      expect(sheet.style.getPropertyValue('--sheet-w')).toBe('700px')
      fireEvent.pointerUp(handle, { pointerId: 1 })
      expect(document.body.style.userSelect).toBe('')
    })
  })

  it('선택 띠의 Create taskset 은 고른 task 를 담아 열고, 대화상자에서 체크를 풀어도 선택은 남는다', async () => {
    const user = userEvent.setup()
    const sent = stubApi({ admin: true })
    renderPage(`${DETAIL}&tab=tasks`)

    await user.click(await screen.findByRole('checkbox', { name: 'fix-git 선택' }))
    await user.click(screen.getByRole('checkbox', { name: 'mailman 선택' }))
    const bar = screen.getByRole('region', { name: tr('datasets.selectionBar.label') })
    expect(bar).toHaveTextContent('선택한 task 2 · dataset 1개')

    await user.click(within(bar).getByRole('button', { name: 'Create taskset' }))
    let dialog = await screen.findByRole('dialog', { name: 'New taskset' })
    expect(within(dialog).getByRole('radio', { name: 'Selected 2' })).toBeChecked()
    await user.click(within(dialog).getByRole('checkbox', { name: 'mailman' }))
    expect(within(dialog).getByRole('radio', { name: 'Selected 1' })).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(
      screen.getByRole('region', { name: tr('datasets.selectionBar.label') }),
    ).toHaveTextContent('선택한 task 2')

    await user.click(screen.getByRole('button', { name: 'Create taskset' }))
    dialog = await screen.findByRole('dialog', { name: 'New taskset' })
    await user.type(within(dialog).getByLabelText('Name'), 'smoke-2')
    await user.click(within(dialog).getByRole('button', { name: 'Create & Publish' }))

    await waitFor(() =>
      expect(
        screen.queryByRole('region', { name: tr('datasets.selectionBar.label') }),
      ).not.toBeInTheDocument(),
    )
    expect(sent.find((s) => s.method === 'POST')?.body).toEqual({
      name: 'smoke-2',
      description: '',
      dataset: 'terminal-bench',
      dataset_version: '2.0',
      task_names: ['fix-git', 'mailman'],
      published: true,
    })
    expect(
      await screen.findByText(tr('datasets.detail.taskSetCreatedPublished', { name: 'smoke-2' })),
    ).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /Tasksets/ })).toHaveAttribute('data-state', 'active'),
    )
  })

  it('Run 이 있는 taskset 의 Edit 는 이름과 task 를 읽기 전용으로 연다', async () => {
    const user = userEvent.setup()
    stubApi({ admin: true })
    renderPage(`${DETAIL}&tab=tasksets`)

    await screen.findByRole('tab', { name: 'Manage' })
    const row = (await screen.findByText('agent-hackathon-easy')).closest('tr')!
    await user.click(within(row).getByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog', { name: 'Edit taskset' })
    expect(within(dialog).getByLabelText('Name')).toBeDisabled()
    expect(within(dialog).getByText('Tasks (2)')).toBeInTheDocument()
    expect(within(dialog).queryByRole('checkbox', { name: 'fix-git' })).not.toBeInTheDocument()
    expect(dialog).toHaveTextContent(tr('datasets.taskSetDialog.introLockedByRuns', { count: 3 }))
  })

  it('Duplicate 는 비어 있는 -copy 이름으로 Hidden taskset 을 만들고 그 페이지를 연다', async () => {
    const user = userEvent.setup()
    const sent = stubApi({ admin: true, sets: [LOCKED, DRAFT, COPY] })
    renderPage(`${DETAIL}&tab=tasksets`)

    await screen.findByRole('tab', { name: 'Manage' })
    const row = (await screen.findByText('agent-hackathon-easy')).closest('tr')!
    await user.click(within(row).getByRole('button', { name: 'Duplicate' }))

    await waitFor(() => expect(sent.some((s) => s.method === 'POST')).toBe(true))
    expect(sent.find((s) => s.method === 'POST')?.body).toMatchObject({
      name: 'agent-hackathon-easy-copy2',
      task_names: ['fix-git', 'mailman'],
      published: false,
    })
    // Duplicating reads and draws the new taskset page; the toast is checked after it is drawn.
    expect(
      await screen.findByRole('heading', { name: 'agent-hackathon-easy-copy2' }),
    ).toBeInTheDocument()
    expect(
      screen.getByText(/agent-hackathon-easy-copy2\(숨김\) 을\(를\) 만들었습니다/),
    ).toBeInTheDocument()
  })

  it('Use in New Experiment 는 고른 taskset 을 담아 New Experiment 를 만들고 Add runs 로 간다', async () => {
    const user = userEvent.setup()
    stubApi({ sets: [LOCKED, { ...DRAFT, published: true }] })
    renderPage(DETAIL)

    await user.click(await screen.findByRole('button', { name: 'Use in New Experiment' }))
    const pick = await screen.findByRole('dialog', {
      name: tr('datasets.useInNewExperiment.title'),
    })
    await user.click(within(pick).getByRole('radio', { name: 'agent-hackathon-medium' }))
    await user.click(within(pick).getByRole('button', { name: 'Open New Experiment' }))

    const form = await screen.findByRole('dialog', { name: 'New Experiment' })
    expect(form).toHaveTextContent(
      trText('experiments.formDialog.startsWithTaskSet', { name: 'agent-hackathon-medium' }),
    )
    await user.type(within(form).getByLabelText('Name'), 'try')
    await user.click(within(form).getByRole('button', { name: 'Create' }))

    expect(await screen.findByTestId('where')).toHaveTextContent(
      `/experiments/x-new?add_runs=1&add_runs_taskset=${DRAFT.id}`,
    )
  })

  // Noon of 09/10 in the local time zone, so the screen shows 09/10 in any zone.
  const PUBLISHED_AT = new Date(2026, 8, 10, 12).toISOString()
  const AT = '09/10'

  it.each<[string, object, () => string]>([
    [
      '공개한 사람과 날짜',
      {},
      () => tr('datasets.manage.publishedByAt', { by: '@octocat', at: AT }),
    ],
    [
      '공개한 사람만',
      { published_at: null },
      () => tr('datasets.manage.publishedBy', { by: '@octocat' }),
    ],
    ['공개한 날짜만', { published_by: null }, () => tr('datasets.manage.publishedAt', { at: AT })],
    ['공개 기록 없음', { published_by: null, published_at: null }, () => ''],
  ])('Manage 의 공개 문구, %s', async (_, over, published) => {
    stubApi({
      admin: true,
      datasets: [dataset({ published_at: PUBLISHED_AT, ...over })],
      accountNames: [{ email: 'admin@example.com', account_name: 'octocat' }],
    })
    renderPage(`${DETAIL}&tab=manage`)

    await waitFor(() =>
      expect(
        screen.getByText(trPattern('datasets.manage.usage', { experiments: 0, runs: 0 }))
          .textContent,
      ).toBe(published() + tr('datasets.manage.usage', { experiments: 0, runs: 0 })),
    )
  })
})

describe('받지 못한 목록', () => {
  it('카드는 Run, taskset 목록을 받기 전에 Runs 와 Published tasksets 를 0 대신 – 로 적는다', async () => {
    stubApi({ hold: { '/api/runs': 'pending', '/api/task-sets': 'pending' } })
    renderPage()

    const card = await screen.findByRole('link', { name: 'Terminal-Bench 2.0' })
    const value = (label: string) => within(card).getByText(label).nextElementSibling
    expect(value('Runs')).toHaveTextContent(/^–$/)
    expect(value('Published tasksets')).toHaveTextContent(/^–$/)
  })

  it.each([
    ['받기 전에', 'pending', '불러오는 중…'],
    ['받지 못하면', 'failed', '불러오지 못했습니다'],
  ] as const)('카드는 Best score 를 %s 기록 없음의 — 대신 – 로 적는다', async (_, hold, why) => {
    stubApi({ hold: { '/api/datasets/best': hold } })
    renderPage()

    const card = await screen.findByRole('link', { name: 'Terminal-Bench 2.0' })
    const best = within(card).getByText('Best score').nextElementSibling
    await waitFor(() => expect(best).toHaveAttribute('title', why))
    expect(best).toHaveTextContent(/^–$/)
  })

  it('카드는 Best score 를 받았지만 그 dataset 의 기록이 없으면 — 로 적고 불러오는 중이라 하지 않는다', async () => {
    const OTHER = dataset({
      name: 'other/bench',
      version: '1.0',
      title: 'Other Bench',
      published: true,
    })
    stubApi({ datasets: [TB, OTHER] })
    renderPage()

    const tb = await screen.findByRole('link', { name: 'Terminal-Bench 2.0' })
    expect(await within(tb).findByText('62%')).toBeInTheDocument()
    const card = screen.getByRole('link', { name: 'Other Bench' })
    const best = within(card).getByText('Best score').nextElementSibling
    expect(best).toHaveTextContent(/^—$/)
    expect(best).not.toHaveAttribute('title')
  })

  it('관리자 목록은 dataset 목록을 받기 전에 Published, All registry 수를 0 으로 적지 않는다', async () => {
    stubApi({ admin: true, hold: { '/api/datasets': 'pending' } })
    renderPage()

    expect(await screen.findByRole('radio', { name: 'Published (–)' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'All registry (–)' })).toBeInTheDocument()
    // #1882: no description paragraph while the list is still loading either.
    const header = screen.getByRole('heading', { name: 'Datasets' }).closest('header')!
    expect(header.querySelector('p')).toBeNull()
  })

  it.each([
    ['admin list', true],
    ['member catalog', false],
  ] as const)('Datasets %s header has no description paragraph', async (_, admin) => {
    stubApi({ admin })
    renderPage()

    const heading = await screen.findByRole('heading', { name: 'Datasets' })
    // The admin flag arrives after the first render; wait until each list has loaded.
    if (admin) await screen.findByRole('radio', { name: 'All registry (3)' })
    else await screen.findByRole('link', { name: 'Terminal-Bench 2.0' })
    expect(heading.closest('header')!.querySelector('p')).toBeNull()
    expect(screen.queryByText(/관리자만|실험에 사용할 수 있는/)).not.toBeInTheDocument()
  })

  it('Tasks 탭은 task 목록을 받기 전에 걸린 task 수를 0 으로 적지 않는다', async () => {
    stubApi({ admin: true, hold: { '/api/datasets/terminal-bench/2.0/tasks': 'pending' } })
    renderPage(`${DETAIL}&tab=tasks`)

    await waitFor(() => {
      expect(screen.getByText(tr('datasets.tasks.loading'))).toBeInTheDocument()
      expect(screen.getByText(/^– \/ \d+$/)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /^Select all\s*$/ })).toBeDisabled()
    })
  })

  it.each([
    ['받기 전에', 'pending'],
    ['받지 못하면', 'failed'],
  ] as const)(
    'New taskset 은 task 목록을 %s All tasks 와 Select all 의 수를 0 으로 적지 않는다',
    async (_, hold) => {
      const user = userEvent.setup()
      stubApi({ admin: true, hold: { '/api/datasets/terminal-bench/2.0/tasks': hold } })
      renderPage(DETAIL)

      await user.click(await screen.findByRole('button', { name: /New taskset/ }))
      const dialog = await screen.findByRole('dialog', { name: 'New taskset' })
      expect(within(dialog).getByRole('radio', { name: 'All tasks · –' })).toBeInTheDocument()
      expect(within(dialog).getByRole('button', { name: /^Select all\s*$/ })).toBeDisabled()
    },
  )

  it('관리자 표는 Run, taskset 목록 조회가 실패하면 Experiments 와 Runs 칸을 – 로 적는다', async () => {
    stubApi({ admin: true, hold: { '/api/runs': 'failed', '/api/task-sets': 'failed' } })
    renderPage()

    const row = (await screen.findByText('terminal-bench')).closest('tr')!
    const cells = within(row).getAllByRole('cell')
    expect(cells[5]).toHaveTextContent(/^–$/)
    expect(cells[6]).toHaveTextContent(/^–$/)
  })

  it('dataset 상세는 taskset 목록을 받기 전에 Tasksets 개수와 없음 안내를 적지 않는다', async () => {
    stubApi({ hold: { '/api/task-sets': 'pending' } })
    renderPage(`${DETAIL}&tab=tasksets`)

    expect(await screen.findByRole('tab', { name: 'Tasksets (–)' })).toBeInTheDocument()
    expect(screen.getByText(tr('datasets.format.tasksetsLoading'))).toBeInTheDocument()
    expect(screen.queryByText(trPattern('datasets.tasksets.empty'))).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Use in New Experiment' })).toBeDisabled()
  })

  it('About 탭은 집계와 task 를 받기 전에 Run 없음, 기록 없음, metadata 없음 대신 불러오는 중을 적는다', async () => {
    stubApi({
      hold: {
        '/api/datasets/terminal-bench/2.0/stats': 'pending',
        '/api/datasets/terminal-bench/2.0/tasks': 'pending',
      },
    })
    renderPage(DETAIL)

    expect(
      (await screen.findAllByText(tr('datasets.format.loading'))).length,
    ).toBeGreaterThanOrEqual(4)
    expect(screen.queryByText(tr('datasets.taskSet.noRuns'))).not.toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.about.noRecord'))).not.toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.taskSet.noMetadata'))).not.toBeInTheDocument()
  })

  it('About 탭은 집계 조회가 실패하면 불러오지 못했다고 적는다', async () => {
    stubApi({ hold: { '/api/datasets/terminal-bench/2.0/stats': 'failed' } })
    renderPage(DETAIL)

    expect(
      (await screen.findAllByText(tr('datasets.format.loadFailed'))).length,
    ).toBeGreaterThanOrEqual(3)
    expect(screen.queryByText(tr('datasets.taskSet.noRuns'))).not.toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.about.noRecord'))).not.toBeInTheDocument()
  })

  it('Usage 탭은 Run 목록 조회가 실패하면 Run 이 없다고 적지 않고 Runs 를 – 로 적는다', async () => {
    stubApi({ hold: { '/api/runs': 'failed', '/api/task-sets': 'pending' } })
    renderPage(`${DETAIL}&tab=usage`)

    expect(await screen.findByText(tr('datasets.format.runsLoadFailed'))).toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.usage.empty'))).not.toBeInTheDocument()
    expect(screen.getByText('Runs').querySelector('b')).toHaveTextContent(/^–$/)
    expect(screen.getByText('Experiments').querySelector('b')).toHaveTextContent(/^–$/)
    expect(screen.getByText(tr('datasets.format.tasksetsLoading'))).toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.usage.noExperiments'))).not.toBeInTheDocument()
  })

  it('Manage 탭은 목록을 받기 전에 Experiment, Run, taskset 수를 0 으로 적지 않는다', async () => {
    stubApi({ admin: true, hold: { '/api/runs': 'pending', '/api/task-sets': 'pending' } })
    const tb = await (async () => {
      renderPage(`${DETAIL}&tab=manage`)
      return screen.findByText(trPattern('datasets.manage.usage', { experiments: '–', runs: '–' }))
    })()

    expect(tb).toHaveTextContent(tr('datasets.manage.usage', { experiments: '–', runs: '–' }))
    const tasksets = screen.getByText('Tasksets', { selector: 'th, dt, td, div, span' })
    expect(tasksets.closest('tr, [data-slot]')).toHaveTextContent(/Tasksets\s*–/)
  })

  it('About 탭은 집계를 받고 Run 목록을 받기 전이면 Best score 줄의 Runs 수를 – 로 적는다', async () => {
    stubApi({ hold: { '/api/runs': 'pending' }, stats: { ...STATS, best: BEST } })
    renderPage(DETAIL)

    expect(await screen.findByText(/· Runs –$/)).toBeInTheDocument()
  })

  it('Usage 탭은 집계를 받기 전에 Best score 의 설명을 Run 없음으로 적지 않는다', async () => {
    stubApi({ hold: { '/api/datasets/terminal-bench/2.0/stats': 'pending' } })
    renderPage(`${DETAIL}&tab=usage`)

    const best = (await screen.findByText(/Best score/)).closest('span')!
    expect(best).toHaveAttribute('title', tr('datasets.format.loading'))
  })

  it('task 상세는 taskset 목록을 받기 전에 포함된 taskset 이 없다고 적지 않는다', async () => {
    const user = userEvent.setup()
    stubApi({ hold: { '/api/task-sets': 'pending' } })
    renderPage(`${DETAIL}&tab=tasks`)

    await user.click(await screen.findByText('fix-git'))
    const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
    const label = within(sheet).getByText(tr('datasets.taskSheet.includedIn'))
    expect(label.nextElementSibling).toHaveTextContent(tr('datasets.format.loading'))
  })

  it('Tasks 탭과 task 상세는 집계를 받기 전에 기록 없음, Run 이 없습니다를 적지 않는다', async () => {
    const user = userEvent.setup()
    stubApi({ hold: { '/api/datasets/terminal-bench/2.0/stats': 'pending' } })
    renderPage(`${DETAIL}&tab=tasks`)

    const row = (await screen.findByText('fix-git')).closest('tr')!
    expect(within(row).getByText(tr('datasets.format.loading'))).toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.about.noRecord'))).not.toBeInTheDocument()
    await user.click(screen.getByText('fix-git'))
    const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
    expect(within(sheet).getByText(tr('datasets.format.statsLoading'))).toBeInTheDocument()
    expect(
      within(sheet).queryByText(trPattern('datasets.taskSheet.noRuns')),
    ).not.toBeInTheDocument()
  })

  it('task 상세는 집계 조회가 실패하면 불러오는 중이 아니라 불러오지 못했다고 적는다', async () => {
    const user = userEvent.setup()
    stubApi({ hold: { '/api/datasets/terminal-bench/2.0/stats': 'failed' } })
    renderPage(`${DETAIL}&tab=tasks`)

    await user.click(await screen.findByText('fix-git'))
    const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
    expect(
      await within(sheet).findByText(tr('datasets.format.statsLoadFailed')),
    ).toBeInTheDocument()
    expect(within(sheet).queryByText(tr('datasets.format.statsLoading'))).not.toBeInTheDocument()
  })

  it('taskset 페이지의 task 행은 집계 조회가 실패하면 기록 없음 대신 불러오지 못했다고 적는다', async () => {
    stubApi({ hold: { '/api/datasets/terminal-bench/2.0/stats': 'failed' } })
    renderPage(`/datasets?taskset=${LOCKED.id}`)

    const row = (await screen.findByText('mailman')).closest('tr')!
    expect(await within(row).findByText(tr('datasets.format.loadFailed'))).toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.about.noRecord'))).not.toBeInTheDocument()
  })

  it('task 상세의 Recent runs 는 조회가 실패하면 없음 대신 불러오지 못했다고 적는다', async () => {
    const user = userEvent.setup()
    stubApi({ hold: { '/api/datasets/terminal-bench/2.0/task-runs': 'failed' } })
    renderPage(`${DETAIL}&tab=tasks`)

    await user.click(await screen.findByText('fix-git'))
    const sheet = await screen.findByRole('dialog', { name: 'Task fix-git' })
    expect(await within(sheet).findByText(tr('datasets.format.loadFailed'))).toBeInTheDocument()
  })

  it('taskset 페이지는 task 와 Run 을 받기 전에 metadata 없음, Run 없음을 적지 않는다', async () => {
    stubApi({
      hold: { '/api/runs': 'pending', '/api/datasets/terminal-bench/2.0/tasks': 'pending' },
    })
    renderPage(`/datasets?taskset=${LOCKED.id}`)

    await screen.findByRole('heading', { name: /agent-hackathon-easy/, level: 2 })
    expect(screen.getAllByText(tr('datasets.format.loading')).length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText(tr('datasets.taskSet.noRuns'))).not.toBeInTheDocument()
    expect(screen.queryByText(tr('datasets.taskSet.noMetadata'))).not.toBeInTheDocument()
  })

  it('taskset 페이지의 Duplicate 는 taskset 목록이 실패하면 겹칠 수 있는 이름으로 만들지 않는다', async () => {
    const user = userEvent.setup()
    const sent = stubApi({ admin: true, hold: { '/api/task-sets': 'failed' } })
    renderPage(`/datasets?taskset=${LOCKED.id}`)

    await screen.findByRole('heading', { name: /agent-hackathon-easy/, level: 2 })
    await user.click(screen.getByRole('button', { name: 'Duplicate' }))

    expect(
      await screen.findByText(trPattern('datasets.messages.duplicateNameUnknown')),
    ).toBeInTheDocument()
    expect(sent.some((s) => s.method === 'POST')).toBe(false)
  })
})

describe('taskset 페이지', () => {
  it('주소의 taskset 을 열고 task 표에 Solve cost, Solve time 열이 있다', async () => {
    stubApi()
    renderPage(`/datasets?taskset=${LOCKED.id}`)

    expect(
      await screen.findByRole('heading', { name: /agent-hackathon-easy/, level: 2 }),
    ).toBeInTheDocument()
    const table = screen.getByRole('table')
    expect(within(table).getByRole('columnheader', { name: /Solve cost/ })).toBeInTheDocument()
    expect(await within(table).findByText('mailman')).toBeInTheDocument()
    expect(within(table).queryByText('regex-log')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Use in New Experiment' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument()
  })
})
