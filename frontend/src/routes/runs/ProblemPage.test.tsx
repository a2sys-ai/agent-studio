import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { ProblemDetail, ProblemResult, RunSummary } from '@/api/queries/runs'
import type { TaskDefinition } from '@/api/queries/tasks'
import { CrumbsProvider, useCurrentCrumbs } from '@/layouts/crumbs'
import { ProblemPage } from '@/routes/runs/ProblemPage'
import { PREVIEW_CHARS } from '@/routes/runs/problem/FilesTab'
import { createTestQueryClient } from '@/test/queryClient'
import { makeRun } from '@/test/runs'
import { REVIEWBENCH } from '@/test/scoring'
import { SIGNED_IN_ME } from '@/test/setup'
import { TRACE } from '@/test/trace'
import { tr, trPattern } from '@/test/tr'

const RUN_ID = '11111111-2222-3333-4444-555555555555'
const TASK = 'terminal-bench/fix-git'

/**
 * The server's runtime table; the Trace panel's empty state depends on it.
 * `RUNTIMES` in backend `services/runs.py` is the source.
 */
const RUNTIMES = [
  {
    name: 'terminus-2',
    requires_repo: false,
    takes_entry_file: false,
    takes_version: false,
    collects_trace: true,
    takes_log_level: false,
    takes_config_specs: false,
    options: [],
  },
  {
    // This runtime is fetched from a repo, yet harbor writes the dump, so it is true.
    name: 'pi',
    requires_repo: true,
    takes_entry_file: false,
    takes_version: false,
    collects_trace: true,
    takes_log_level: false,
    takes_config_specs: false,
    options: [],
  },
  {
    // The registered repo writes the dump, so it is false. The empty state check below uses this
    // row.
    name: 'deepseek-harness',
    requires_repo: true,
    takes_entry_file: true,
    takes_version: false,
    collects_trace: false,
    takes_log_level: false,
    takes_config_specs: false,
    options: [],
  },
]

const EXPERIMENT = 'exp-1'
const VARIANT = 'variant-1'
const BASE = `/experiments/${EXPERIMENT}/runs/${VARIANT}/repeats/${RUN_ID}/problems/${encodeURIComponent(TASK)}`

const RUN: RunSummary = makeRun({
  id: RUN_ID,
  experiment_id: EXPERIMENT,
  variant_id: VARIANT,
  run_id: 'ap-1a6af418',
  agent_ref: 'main',
  agent_runtime: 'terminus-2',
  benchmark: 'terminal-bench',
  subset: 'terminal-bench-2-1',
  model: 'openrouter/nvidia/nemotron-3-ultra-550b',
})

const PROBLEM: ProblemDetail = {
  task: TASK,
  trial_name: 'fix-git__vNVhYRq',
  reward: 1,
  resolved: true,
  exception: false,
  exception_type: null,
  exception_message: null,
  pod_exit: null,
  source: 'terminal-bench/terminal-bench-2-1',
  model: 'nvidia/nemotron-3-ultra-550b',
  provider: 'openrouter',
  cost_usd: 0,
  tokens_input: 35309,
  tokens_output: 2243,
  tokens_cached: 8192,
  started_at: '2026-07-13T09:30:53',
  finished_at: '2026-07-13T09:32:00',
  tests: [{ name: 'test_outputs.py::test_about_file', status: 'passed', duration_ms: 0.65 }],
}

const DEFINITION: TaskDefinition = {
  dataset: 'terminal-bench',
  version: '2.0',
  name: 'fix-git',
  git_url: 'https://github.com/laude-institute/terminal-bench-2.git',
  git_commit_id: '69671fbaac6d67a7ef0dfec016cc38a64ef7a77c',
  path: 'fix-git',
  instruction: 'I just made some changes to my personal site and checked out master.',
  fail_to_pass: null,
  pass_to_pass: null,
  solution: '#!/bin/bash\ngit checkout -b recovery-branch\n',
  solution_format: 'script',
  task_toml: null,
}

const FEEDBACK = {
  verdict: 'unhelpful',
  corrected_cause: 'environment_error',
  note: 'exit 137 은 OOM 이다.',
  updated_at: '2026-09-10T05:32:00',
}

const TRIAL_LOG = 'Collecting main service artifacts'
const TEST_STDOUT = '1 failed, 1 passed in 0.05s'

/** Artifacts the trial left. The screen does not decide names, so this list is the left column. */
const FILES = [
  { path: 'agent/acp.txt', size: 1354, text: true },
  { path: 'artifacts/env.tar', size: 2048, text: false },
  { path: 'trial.log', size: 3769, text: true },
  { path: 'verifier/test-stdout.txt', size: 1448, text: true },
]

/** Progress a running run publishes; trial names are only here while there are no artifacts. */
const PROGRESS = {
  updated_at: '2026-08-17T04:12:33+00:00',
  total: 6,
  trials: [
    {
      task: TASK,
      trial: 'fix-git__Kp3mQz9',
      phase: 'agent',
      trace_id: 'b4e3c2d5e6f7a8b9c0d1e2f3a4b5c6d7',
      reward: null,
      exception: null,
    },
  ],
  usage: { tokens_input: null, tokens_output: null, tokens_cached: null, cost_usd: null },
}

/** This repeat's per-problem results; the median and other repeat cells count from here. */
const RESULT: ProblemResult = {
  task: TASK,
  trial_name: PROBLEM.trial_name,
  reward: 1,
  resolved: true,
  exception: false,
  cost: 0,
} as ProblemResult

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function urlOf(input: RequestInfo | URL) {
  return typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
}

function asked() {
  return vi.mocked(fetch).mock.calls.map(([input]) => urlOf(input))
}

/** Run results (GCS) and problem definitions (GitHub) have different sources; split so either can
 * fail alone. */
function stubProblem({
  problem,
  definition,
  run,
  runs,
  results,
  progress,
  files,
  raw,
  trace,
  runlog,
  analysis,
  feedback,
  causes,
  evaluations,
  causeCheck,
  verdictCheck,
  steps,
  grafana = null,
}: {
  problem?: Response
  definition?: Response
  run?: Response
  runs?: Response
  results?: Response
  progress?: Response
  files?: Response
  raw?: Response
  trace?: Response
  runlog?: Response
  analysis?: Response
  feedback?: Response
  causes?: Response
  evaluations?: Response
  causeCheck?: Response
  verdictCheck?: Response
  steps?: Response
  /** Grafana address from the deployment settings */
  grafana?: string | null
} = {}) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = urlOf(input)
      const path = new URL(url, 'http://localhost').pathname
      if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
      if (url.includes('/api/runtimes')) return json(RUNTIMES)
      if (path === '/api/monitoring') return json({ grafana_url: grafana })
      // The run response carries the grading method; the dataset list has only published versions.
      if (path === '/api/datasets') return json([])
      if (url.includes('/bundle')) return new Response(new Blob(['PK']))
      if (path === '/api/runs') return runs ?? json([RUN])
      if (url.includes('/problems/analysis/feedback')) return feedback ?? json(FEEDBACK)
      if (url.includes('/problems/analysis')) {
        return analysis ?? json({ detail: 'not analysed' }, 404)
      }
      if (url.includes('/problems/files')) return files ?? json(FILES)
      if (url.includes('/problems/evaluations')) return evaluations ?? json([])
      if (url.includes('/reward-checks')) return json([])
      if (url.includes('/problems/steps')) return steps ?? json([])
      if (url.includes('/problems/cause-check')) return causeCheck ?? json({ detail: 'no' }, 409)
      if (url.includes('/problems/verdict-check')) {
        return verdictCheck ?? json({ detail: 'no' }, 409)
      }
      if (url.includes('/problems/raw')) {
        if (raw) return raw
        return json({ content: url.includes('test-stdout') ? TEST_STDOUT : TRIAL_LOG })
      }
      if (url.includes('/trace/inherited')) return json([])
      // Checked before `/trace`; the run log is fetched separately from the trace.
      if (url.includes('/trace/runlog'))
        return runlog ?? json({ records: [], unreadable: false, truncated: false })
      if (url.includes('/trace')) return trace ?? json({ trace_id: null, nodes: [] })
      if (url.includes('/problems')) return problem ?? json(PROBLEM)
      if (url.includes('/results')) return results ?? json([RESULT])
      if (url.includes('/causes')) return causes ?? json({})
      if (url.includes('/rollout')) return json(null)
      // Finished runs have no such object.
      if (url.includes('/progress')) return progress ?? json({ detail: 'not found' }, 404)
      if (url.includes('/api/tasks')) return definition ?? json(DEFINITION)
      if (url.includes(`/api/runs/${RUN_ID}`)) return run ?? json(RUN)
      throw new Error(`unstubbed request: ${url}`)
    }),
  )
}

/** Wait until the screen has received the trial result. */
function arrived() {
  return screen.findAllByText(PROBLEM.trial_name)
}

function CrumbsProbe() {
  const crumbs = useCurrentCrumbs()
  return (
    <p data-testid="crumbs">
      {(crumbs ?? []).map((c) => `${c.label}${c.suffix ?? ''}=${c.to}`).join(' | ')}
    </p>
  )
}

function renderPage(suffix = '') {
  const pattern = '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task'
  return render(
    <QueryClientProvider client={createTestQueryClient()}>
      <MemoryRouter initialEntries={[`${BASE}${suffix}`]}>
        <CrumbsProvider>
          <CrumbsProbe />
          <Routes>
            <Route path="/experiments" element={<p>experiments list</p>} />
            {['', '/evaluation', '/trace', '/runlog', '/files'].map((tab) => (
              <Route key={tab} path={`${pattern}${tab}`} element={<ProblemPage />} />
            ))}
          </Routes>
        </CrumbsProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('ProblemPage', () => {
  beforeEach(() => stubProblem())

  it('연속 점수 실행은 문제 목록처럼 결과를 데이터셋 단위의 reward 값으로 적는다', async () => {
    stubProblem({
      run: json({ ...RUN, benchmark: 'reviewbench', mean_scored: true, scoring: REVIEWBENCH }),
      problem: json({ ...PROBLEM, reward: 0.62, resolved: false }),
    })
    renderPage()

    expect(await arrived()).not.toHaveLength(0)
    expect(await screen.findByText('reward 62.0')).toBeInTheDocument()
    expect(screen.queryByText('failed')).not.toBeInTheDocument()
    expect(screen.getAllByText('62.0').length).toBeGreaterThan(0)
  })

  it('머리 줄이 Run 라벨, 반복 번호, task 순번과 다른 반복의 같은 task 를 보인다', async () => {
    const other = makeRun({
      id: 'run-2',
      run_id: 'ap-2',
      experiment_id: EXPERIMENT,
      variant_id: VARIANT,
      created_at: '2026-08-05T00:00:00',
    })
    stubProblem({
      run: json({ ...RUN, task_names: ['fix-git', 'regex-log', 'tar-extract'] }),
      runs: json([RUN, other]),
    })
    renderPage()
    await arrived()

    expect(screen.getByTestId('crumbs').textContent).toMatch(
      new RegExp(
        `^Experiments=/experiments \\| .+=/experiments/${EXPERIMENT} \\| .+ · .+#1=/experiments/${EXPERIMENT}/runs/${VARIANT}/repeats/${RUN_ID}$`,
      ),
    )
    expect(screen.getByText('· task 1 / 3')).toBeInTheDocument()
    // As the first problem, Prev is disabled and Next goes to the next problem in the same tab.
    expect(screen.getByRole('button', { name: 'Prev' })).toBeDisabled()
    expect(screen.getByRole('link', { name: 'Next' })).toHaveAttribute(
      'href',
      `/experiments/${EXPERIMENT}/runs/${VARIANT}/repeats/${RUN_ID}/problems/regex-log`,
    )
    expect(await screen.findByRole('link', { name: '#2 resolved' })).toHaveAttribute(
      'href',
      `/experiments/${EXPERIMENT}/runs/${VARIANT}/repeats/run-2/problems/${encodeURIComponent(TASK)}`,
    )
  })

  it('trial 결과를 받지 못하면 KPI 에 tests 0 / 0 passed 를 적지 않는다', async () => {
    stubProblem({
      problem: json({ detail: 'boom' }, 500),
      results: json([{ ...RESULT, reward: 0, resolved: false }]),
    })
    renderPage()

    expect(await screen.findByText('tests – / – passed')).toBeInTheDocument()
    expect(screen.queryByText('tests 0 / 0 passed')).not.toBeInTheDocument()
  })

  it('문제 정의는 레지스트리가 아는 이름으로 부른다', async () => {
    renderPage()
    await screen.findByText(DEFINITION.instruction)

    // The artifact's task is `<org>/<task>`, but the registry knows only the last segment.
    const url = asked().find((one) => one.includes('/api/tasks'))
    expect(url).toContain('task=fix-git')
    expect(url).not.toContain('terminal-bench%2Ffix-git')
  })

  it('문제 설명과 그 출처, 보여 주는 판본을 보인다', async () => {
    renderPage()

    expect(await screen.findByText(DEFINITION.instruction)).toBeInTheDocument()
    const source = screen.getByRole('link', { name: /terminal-bench-2/ })
    expect(source).toHaveAttribute(
      'href',
      'https://github.com/laude-institute/terminal-bench-2/tree/69671fbaac6d67a7ef0dfec016cc38a64ef7a77c/fix-git',
    )
    // The run ran on terminal-bench-2-1, but the registry keeps only 2.0.
    expect(source).toHaveAttribute('title', 'terminal-bench 2.0')
  })

  it('git 좌표가 없는 package task 는 출처에 판본만 적고 링크를 걸지 않는다', async () => {
    stubProblem({
      definition: json({
        ...DEFINITION,
        dataset: 'terminal-bench/terminal-bench-2-1',
        version: 'sha256:7d7bdc1c',
        git_url: '',
        git_commit_id: '',
        path: '',
      }),
    })
    renderPage()

    await screen.findByText(DEFINITION.instruction)
    expect(
      screen.getByText('terminal-bench/terminal-bench-2-1 sha256:7d7bdc1c'),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('link', { name: /^(?!.*\(으\)로 돌아가기$).*@/ }),
    ).not.toBeInTheDocument()
  })

  it('GitHub 가 아닌 git 주소는 링크 없이 dataset@커밋 한 줄로 적는다', async () => {
    stubProblem({
      definition: json({
        ...DEFINITION,
        dataset: 'terminus-bench/terminal-bench-2-1',
        git_url: 'https://gitlab.example/benchmarks/terminal-bench-2-1.git',
        git_commit_id: '94bc6a7aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
        path: '',
      }),
    })
    renderPage()

    await screen.findByText(DEFINITION.instruction)
    expect(screen.getByText('terminus-bench/terminal-bench-2-1@94bc6a7')).toHaveClass('font-mono')
    expect(
      screen.queryByRole('link', { name: /^(?!.*\(으\)로 돌아가기$).*@/ }),
    ).not.toBeInTheDocument()
  })

  it('Gold solution 은 접혀 있다', async () => {
    renderPage()

    const toggle = await screen.findByText('Gold solution · solve.sh')
    expect(screen.queryByText(/git checkout -b recovery-branch/)).not.toBeInTheDocument()
    await userEvent.click(toggle)
    expect(screen.getByText(/git checkout -b recovery-branch/)).toBeVisible()
  })

  it('문제 정의를 못 읽어도 실행 결과는 그대로 보여 준다', async () => {
    stubProblem({ definition: json({ code: 'not_found', message: 'x' }, 404) })
    renderPage()

    expect(await arrived()).not.toHaveLength(0)
    expect(await screen.findByText(/문제 정의를 불러오지 못했습니다/)).toBeInTheDocument()
  })

  it('names the GitHub request limit when a server without a token is limited', async () => {
    stubProblem({
      definition: json(
        {
          code: 'github_rate_limited_without_token',
          message:
            'The GitHub request limit was reached. Try again later or contact your administrator.',
        },
        502,
      ),
    })
    renderPage()

    expect(await arrived()).not.toHaveLength(0)
    expect(
      await screen.findByText(
        tr('runs.overviewPanels.definitionFailed', {
          message: tr('common.apiError.githubRateLimitedWithoutToken'),
        }),
      ),
    ).toBeInTheDocument()
  })

  it('실행 결과를 못 읽어도 문제 정의는 그대로 보여 준다', async () => {
    stubProblem({ problem: json({ code: 'not_found', message: 'x' }, 404) })
    renderPage()

    expect(await screen.findByText(DEFINITION.instruction)).toBeInTheDocument()
    expect(screen.getByText(/실행 결과를 불러오지 못했습니다/)).toBeInTheDocument()
  })

  it('does not show the Run log tab for a terminus-2 run', async () => {
    renderPage()
    await arrived()
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      'Overview',
      'Trace',
      'Files',
    ])
  })

  it('실행 로그를 남기지 않는 runtime 의 실행에는 Run log 탭이 없다', async () => {
    stubProblem({ run: json({ ...RUN, agent_runtime: 'pi' }) })
    renderPage()
    await arrived()
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      'Overview',
      'Trace',
      'Files',
    ])
  })

  it('실행 로그가 없는 runtime 의 실행에서 Run log 주소를 열면 Overview 로 보낸다', async () => {
    stubProblem({ run: json({ ...RUN, agent_runtime: 'pi' }) })
    renderPage('/runlog')
    await arrived()
    expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('data-state', 'active')
    expect(screen.queryByRole('tab', { name: 'Run log' })).toBeNull()
  })

  it('도는 실행의 문제 상세도 그 trial 의 trace 를 연다', async () => {
    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json(PROGRESS),
    })
    renderPage()

    await userEvent.click(await screen.findByRole('tab', { name: 'Trace' }))

    await vi.waitFor(() =>
      expect(asked().some((url) => url.includes('trial=fix-git__Kp3mQz9'))).toBe(true),
    )
    // Marking a missing grade as failed would make a still-running trial read as failed.
    expect(screen.queryByText('failed')).not.toBeInTheDocument()
  })

  it('도는 실행에서 없는 산출물을 못 읽은 것으로 적지 않는다', async () => {
    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json(PROGRESS),
    })
    renderPage()

    expect(await screen.findByText(/실행이 끝나면 채워집니다/)).toBeInTheDocument()
    expect(screen.getByText(tr('runs.problemPage.liveNotScored'))).toBeInTheDocument()
    expect(screen.queryByText(/실행 결과를 불러오지 못했습니다/)).not.toBeInTheDocument()
  })

  it('says the environment is being prepared while a running task is in the env phase, and shows the turn once the agent runs', async () => {
    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json({ ...PROGRESS, trials: [{ ...PROGRESS.trials[0], phase: 'env' }] }),
    })
    const { unmount } = renderPage()

    // The first Run of a task without an image waits minutes for the build with no trace yet.
    expect(await screen.findByText(tr('runs.problemPage.preparingNote'))).toBeInTheDocument()
    expect(
      screen.queryByText(trPattern('runs.problemPage.liveNote', { turns: /\d+/, elapsed: /.+/ })),
    ).not.toBeInTheDocument()
    unmount()

    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json(PROGRESS),
    })
    renderPage()

    expect(
      await screen.findByText(
        trPattern('runs.problemPage.liveNote', { turns: /\d+/, elapsed: /.+/ }),
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(tr('runs.problemPage.preparingNote'))).not.toBeInTheDocument()
  })

  it('도는 실행에서 차례가 오지 않은 task 는 시작 전이라고 적는다', async () => {
    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json({ ...PROGRESS, trials: [] }),
    })
    renderPage()

    expect(await screen.findByText(tr('runs.problemPage.queued'))).toBeInTheDocument()
    expect(screen.getByText('queued')).toBeInTheDocument()
  })

  it('끝난 실행의 결과에 없는 task 는 돌지 않은 task 라고 적는다', async () => {
    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      results: json([]),
    })
    renderPage()

    expect(await screen.findByText(trPattern('runs.problemPage.notRun'))).toBeInTheDocument()
    expect(screen.getByText('not run')).toBeInTheDocument()
  })

  it('끝난 실행의 문제 상세는 현황을 부르지 않는다', async () => {
    renderPage()
    await arrived()

    expect(asked().filter((url) => url.includes('/progress'))).toEqual([])
  })

  it('없는 Run 이면 그 자리에서 Page Not Found 를 보인다', async () => {
    stubProblem({ run: json({ code: 'not_found', message: 'x' }, 404) })
    renderPage()

    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })

  it('형식이 틀린 Run id 도 그 자리에서 Page Not Found 를 보인다', async () => {
    stubProblem({
      run: json(
        { code: 'validation_failed', message: 'The request does not match the schema.' },
        422,
      ),
    })
    renderPage()

    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })

  it('실행 요약을 읽다 서버가 실패하면 그 사유를 적는다', async () => {
    stubProblem({ run: json({ code: 'forbidden', message: 'boom' }, 403) })
    renderPage()

    expect(await screen.findByText('Run not found')).toBeInTheDocument()
    expect(screen.getByText('boom')).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: tr('common.backButton.label', { label: 'Run' }) }),
    ).toHaveAttribute('href', `/experiments/${EXPERIMENT}/runs/${VARIANT}/repeats/${RUN_ID}`)
    expect(screen.getByTestId('crumbs').textContent).toBe(
      `Experiments=/experiments | Experiment=/experiments/${EXPERIMENT} | Run=/experiments/${EXPERIMENT}/runs/${VARIANT}/repeats/${RUN_ID}`,
    )
  })

  it('Overview 의 Timeline 이 trace 의 span 으로 그려지고 막대는 Trace 의 그 span 으로 간다', async () => {
    stubProblem({ trace: json(TRACE) })
    renderPage()

    const axis = await screen.findByRole('group', { name: tr('runs.timeline.axisLabel') })
    const first = within(axis).getAllByRole('button')[0]
    await userEvent.click(first)

    expect(await screen.findByRole('tab', { name: 'Trace' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
  })

  it('Timeline 막대를 누르면 Trace 탭에서 그 span 이 골라져 있다', async () => {
    stubProblem({ trace: json(TRACE) })
    renderPage()

    const axis = await screen.findByRole('group', { name: tr('runs.timeline.axisLabel') })
    await userEvent.click(within(axis).getAllByRole('button', { name: 'tool write_file' })[1])

    const index = await screen.findByRole('group', { name: tr('trace.tree.spanIndex') })
    const picked = within(index)
      .getAllByRole('button')
      .filter((button) => button.className.includes('bg-primary-weak'))
    expect(picked.map((button) => button.textContent)).toEqual([
      expect.stringMatching(/tool.*write_file/),
    ])
  })

  it('Download problem data 는 보고 있는 문제만 담아 부른다', async () => {
    renderPage()
    await arrived()

    await userEvent.click(screen.getByRole('button', { name: 'Download problem data' }))

    const url = asked().find((one) => one.includes('/bundle'))
    // Without task the whole run comes back; the screen is looking at one problem.
    expect(url).toContain(`task=${encodeURIComponent(TASK)}`)
  })

  it('다운로드 버튼 설명은 이 문제의 것임을 밝힌다', async () => {
    renderPage()
    await arrived()

    expect(screen.getByRole('button', { name: 'Download problem data' })).toHaveAttribute(
      'title',
      tr('runs.downloadBundleButton.titleProblem'),
    )
  })

  it('연속 점수 실행에서 채점이 끝난 문제는 Download problem data 가 켜져 있다', async () => {
    stubProblem({
      run: json({ ...RUN, benchmark: 'reviewbench', mean_scored: true, scoring: REVIEWBENCH }),
      problem: json({ ...PROBLEM, reward: 0.62, resolved: false }),
    })
    renderPage()

    await screen.findAllByText('reward 62.0')
    expect(screen.getByRole('button', { name: 'Download problem data' })).toBeEnabled()
  })

  it('끝나지 않은 문제는 Download problem data 를 비활성으로 둔다', async () => {
    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json(PROGRESS),
    })
    renderPage()

    await screen.findByText(tr('runs.problemPage.liveNotScored'))
    expect(screen.getByRole('button', { name: 'Download problem data' })).toBeDisabled()
  })

  it('Grafana 주소가 없으면 Problem 화면에 Monitor 가 없다', async () => {
    renderPage()
    await arrived()

    expect(screen.queryByText('Monitor')).not.toBeInTheDocument()
  })

  it('Trace 판은 한 번 연 뒤 다른 탭으로 가도 감춘 채 남는다', async () => {
    stubProblem({ trace: json(TRACE) })
    renderPage('/trace')

    expect(await screen.findByRole('tab', { name: 'Trace' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    const panel = document.querySelector('[data-trace-panel]')
    expect(panel).not.toBeNull()

    await userEvent.click(screen.getByRole('tab', { name: 'Overview' }))

    expect(document.querySelector('[data-trace-panel]')).toBe(panel)
    expect(panel).not.toBeVisible()
  })

  it('span 을 약속하지 않는 runtime 의 Trace 판은 수집 스위치를 안내하지 않는다', async () => {
    stubProblem({ run: json({ ...RUN, agent_runtime: 'deepseek-harness' }) })
    renderPage('/trace')

    expect(await screen.findByText(tr('trace.view.noPromiseTitle'))).toBeInTheDocument()
    expect(screen.queryByText('AGENT_TRACE_URI')).not.toBeInTheDocument()
  })

  it('예외 없이 끝난 trial 의 Exception 칸은 기록 없음과 갈린다', async () => {
    renderPage()

    expect(await screen.findByTitle(tr('runs.overviewPanels.exceptionNone'))).toHaveTextContent('–')
  })

  it('캐시 히트율은 입력 토큰을 분모로 정수 퍼센트로 적는다', async () => {
    renderPage()
    await arrived()

    // 8192 / 35309 = 23.2%
    expect(screen.getByText('out 2.2K · cache hit 23%')).toBeInTheDocument()
  })

  it('토큰을 보고하지 않은 trial 의 히트율을 0% 로 접지 않는다', async () => {
    stubProblem({ problem: json({ ...PROBLEM, tokens_cached: null }) })
    renderPage()
    await arrived()

    expect(screen.getByText('out 2.2K · cache hit —')).toBeInTheDocument()
  })

  it('채점되지 않은 trial 은 실패나 예외 없음으로 적지 않는다', async () => {
    stubProblem({
      problem: json({
        ...PROBLEM,
        reward: null,
        raw_reward: null,
        resolved: false,
        exception: null,
        exception_type: null,
        exception_message: null,
        source: null,
      }),
    })
    renderPage()

    expect(await arrived()).not.toHaveLength(0)
    expect(screen.getByText('stopped')).toBeInTheDocument()
    expect(screen.getByText(tr('runs.problemPage.stoppedNotScored'))).toBeInTheDocument()
    expect(screen.queryByText('failed')).not.toBeInTheDocument()
    expect(screen.getByTitle(tr('runs.overviewPanels.exceptionUnknown'))).toHaveTextContent('—')
  })
})

describe('ProblemPage mockup gaps (#742)', () => {
  it('반복이 하나여도 다른 반복 표시줄을 그린다', async () => {
    stubProblem()
    renderPage()
    await arrived()

    expect(screen.getByText('· 다른 반복')).toBeInTheDocument()
    expect(await screen.findByRole('link', { name: '#1 resolved' })).toBeInTheDocument()
  })

  it('다른 반복 칸은 분석한 원인을 라벨 끝에 붙인다', async () => {
    stubProblem({ causes: json({ [TASK]: 'wrong_fix' }) })
    renderPage()
    await arrived()

    expect(await screen.findByRole('link', { name: '#1 resolved' })).toHaveAttribute(
      'title',
      '#1 resolved · wrong fix',
    )
  })

  it('중앙값 문구는 목업처럼 칸에 들어가면 막대 옆에, 모자라면 막대 아래에 둔다', async () => {
    stubProblem({
      results: json([
        { ...RESULT, llm_calls: 4 },
        { ...RESULT, task: 'terminal-bench/other', llm_calls: 8 },
      ]),
    })
    renderPage()
    await arrived()

    const text = (await screen.findAllByText(/실행의 중앙값/))[0]
    expect(text.parentElement).toHaveClass('flex-wrap')
  })

  it('reward check fail 알약은 warn 이다', async () => {
    stubProblem({
      problem: json({
        ...PROBLEM,
        reward: 0,
        raw_reward: 1,
        resolved: false,
        reward_hacking: {
          outcome: 'fail',
          reason: '정답 파일을 읽었다',
          judge_agent: 'terminus-2',
          judge_model: 'test/judge',
          harbor_version: '0.21.0',
          judge_cost_usd: null,
        },
      }),
    })
    renderPage('/evaluation')

    const pill = (await screen.findByText('reward check fail')).closest('[data-slot="status-pill"]')
    expect(pill).toHaveAttribute('data-tone', 'warn')
  })

  it('Timeline 의 종료 문장은 원인 키 대신 풀어 쓴 이름을 쓴다', async () => {
    stubProblem({
      problem: json({ ...PROBLEM, reward: 0, resolved: false }),
      trace: json(TRACE),
      causes: json({ [TASK]: 'wrong_fix' }),
    })
    renderPage()

    expect(await screen.findByText(/에 wrong fix\(으\)로 종료되었습니다/)).toBeInTheDocument()
    expect(screen.queryByText(/wrong_fix/)).not.toBeInTheDocument()
  })
})

describe('ProblemPage Files', () => {
  beforeEach(() => stubProblem())

  /** Each tab of the file list; name and size share one cell. */
  async function fileTabs() {
    const list = await screen.findByRole('tablist', { name: tr('runs.filesTab.filesLabel') })
    return within(list).getAllByRole('tab')
  }

  it('있는 파일만 묶음으로 세우고 텍스트가 아닌 것은 열지 않는다', async () => {
    renderPage('/files')

    const tabs = await fileTabs()
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      'trial.log3.7 KB',
      'acp.txt1.3 KB',
      'test-stdout.txt1.4 KB',
      'env.tar2.0 KB',
    ])
    const binary = screen.getByRole('tab', { name: /env\.tar/ })
    expect(binary).toBeDisabled()
    expect(binary).toHaveAttribute('title', tr('runs.filesTab.notText'))
  })

  it('고른 파일의 원문을 읽는다', async () => {
    renderPage('/files')

    expect(await screen.findByText(TRIAL_LOG)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('tab', { name: /test-stdout/ }))

    expect(await screen.findByText(TEST_STDOUT)).toBeInTheDocument()
  })

  it('근거 링크가 가리킨 파일을 먼저 연다', async () => {
    renderPage(`/files?file=${encodeURIComponent('verifier/test-stdout.txt')}`)

    expect(await screen.findByText(TEST_STDOUT)).toBeInTheDocument()
  })

  it('채점기 원문은 높이를 묶은 상자의 끝에서 열고, 다른 파일은 처음에서 연다', async () => {
    const height = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(5000)
    renderPage('/files')

    const log = (await screen.findByText(TRIAL_LOG)).closest('.overflow-auto')!
    expect(log).toHaveClass('max-h-[640px]')
    expect(log.scrollTop).toBe(0)
    await userEvent.click(screen.getByRole('tab', { name: /test-stdout/ }))
    const stdout = (await screen.findByText(TEST_STDOUT)).closest('.overflow-auto')!
    expect(stdout.scrollTop).toBe(5000)
    height.mockRestore()
  })

  it('없는 묶음은 목록에 자리를 남기지 않는다', async () => {
    stubProblem({ files: json([{ path: 'exception.txt', size: 3950, text: true }]) })
    renderPage('/files')

    await fileTabs()
    const list = screen.getByRole('tablist', { name: tr('runs.filesTab.filesLabel') })
    expect(
      within(list)
        .getAllByRole('group')
        .map((group) => group.getAttribute('aria-label')),
    ).toEqual(['trial/'])
  })

  it('목록에 없는 묶음도 자기 디렉터리로 세우고 이름을 지우지 않는다', async () => {
    stubProblem({
      files: json([
        { path: 'trial.log', size: 10, text: true },
        { path: 'logs/x.txt', size: 20, text: true },
        { path: 'tmp/x.txt', size: 30, text: true },
      ]),
    })
    renderPage('/files')

    const tabs = await fileTabs()
    const list = screen.getByRole('tablist', { name: tr('runs.filesTab.filesLabel') })
    expect(
      within(list)
        .getAllByRole('group')
        .map((group) => group.getAttribute('aria-label')),
    ).toEqual(['trial/', 'logs/', 'tmp/'])
    expect(tabs.map((tab) => tab.textContent)).toEqual(['trial.log10 B', 'x.txt20 B', 'x.txt30 B'])
  })

  it('예외로 끊긴 trial 은 예외 원문을 먼저 열고 그 이유를 적는다', async () => {
    stubProblem({
      problem: json({
        ...PROBLEM,
        reward: 0,
        resolved: false,
        exception: true,
        exception_type: 'NonZeroAgentExitCodeError',
        exception_message: 'Command failed (exit 137)',
      }),
      files: json([
        { path: 'exception.txt', size: 3950, text: true },
        { path: 'trial.log', size: 10573, text: true },
      ]),
      raw: json({ content: 'Traceback (most recent call last):' }),
    })
    renderPage('/files')

    expect(
      await screen.findByText(/NonZeroAgentExitCodeError\. 예외 원문을 먼저 엽니다/),
    ).toBeInTheDocument()
    const lead = screen.getByRole('tab', { name: /exception\.txt/ })
    expect(lead).toHaveAttribute('aria-selected', 'true')
    expect(within(lead).getByText(tr('runs.filesTab.startHere'))).toBeInTheDocument()
  })

  it('채점에서 떨어진 trial 은 채점기 원문을 먼저 연다', async () => {
    stubProblem({ problem: json({ ...PROBLEM, reward: 0, resolved: false }) })
    renderPage('/files')

    expect(await screen.findByText(/채점기 원문을 먼저 엽니다/)).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /test-stdout/ })).toHaveAttribute(
      'aria-selected',
      'true',
    )
  })

  it('연속 점수 문제는 채점기 원문을 먼저 열되 채점에서 떨어졌다고 하지 않는다', async () => {
    stubProblem({
      run: json({ ...RUN, benchmark: 'reviewbench', mean_scored: true, scoring: REVIEWBENCH }),
      problem: json({ ...PROBLEM, reward: 0.62, resolved: false }),
    })
    renderPage('/files')

    expect(await screen.findByText(trPattern('runs.filesTab.leadVerifier'))).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /test-stdout/ })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    expect(screen.queryByText(/채점을 통과하지 못한 trial/)).not.toBeInTheDocument()
    // Every graded problem takes this branch, so no "file to look at first" marker is added.
    expect(screen.queryByText(tr('runs.filesTab.startHere'))).not.toBeInTheDocument()
  })

  it('64 KiB 를 넘는 파일은 앞부분만 그리고 그렇다고 적는다', async () => {
    const big = `${'a'.repeat(PREVIEW_CHARS)}\nTAIL-ONLY-IN-DOWNLOAD`
    stubProblem({
      files: json([{ path: 'trial.log', size: big.length, text: true }]),
      raw: json({ content: big }),
    })
    renderPage('/files')

    expect(await screen.findByText(/앞부분만 미리보기/)).toBeInTheDocument()
    expect(screen.queryByText('TAIL-ONLY-IN-DOWNLOAD')).not.toBeInTheDocument()
  })

  it('작은 파일은 미리보기 표시 없이 다 그린다', async () => {
    renderPage('/files')

    expect(await screen.findByText(TRIAL_LOG)).toBeInTheDocument()
    expect(screen.queryByText(/앞부분만 미리보기/)).not.toBeInTheDocument()
  })

  it('원문의 실패 줄에 색을 준다. ANSI 가 없어 화면이 규칙으로 넣는다', async () => {
    stubProblem({
      files: json([{ path: 'trial.log', size: 200, text: true }]),
      raw: json({
        content: 'Pod x is ready!\nCommand failed\nTraceback (most recent call last):',
      }),
    })
    renderPage('/files')

    const line = async (text: string) =>
      (await screen.findByText(text))
        .closest('[data-line-tone], div')
        ?.getAttribute('data-line-tone')
    expect(await line('Command failed')).toBe('error')
    expect(await line('Traceback (most recent call last):')).toBe('error')
    expect(await line('Pod x is ready!')).toBe('good')
  })

  it('JSON 은 열쇠와 값을 갈라 칠한다', async () => {
    stubProblem({
      files: json([{ path: 'verifier/ctrf.json', size: 40, text: true }]),
      raw: json({ content: '{\n  "status": "passed",\n  "duration": 12\n}' }),
    })
    renderPage('/files')

    expect(await screen.findByText('"status"')).toHaveAttribute('data-token', 'key')
    expect(screen.getByText('"passed"')).toHaveAttribute('data-token', 'string')
    expect(screen.getByText('12')).toHaveAttribute('data-token', 'number')
  })

  it('뷰어 제목은 trial 디렉터리 파일에도 trial/ 을 붙인다', async () => {
    stubProblem({ files: json([{ path: 'exception.txt', size: 10, text: true }]) })
    renderPage('/files')

    expect(await screen.findByRole('heading', { name: 'trial/exception.txt' })).toBeInTheDocument()
  })

  it('.md 파일은 Rendered 로 열리고 Raw 로 원문을 본다', async () => {
    stubProblem({
      files: json([{ path: 'instruction.md', size: 40, text: true }]),
      raw: json({ content: '# 제목\n\n- 하나\n- 둘' }),
    })
    renderPage('/files')

    expect(await screen.findByRole('heading', { name: '제목', level: 1 })).toBeInTheDocument()
    expect(screen.getByText(/^MD · /)).toBeInTheDocument()
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    expect(screen.queryByRole('switch', { name: 'Wrap' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('radio', { name: 'Raw' }))

    expect(screen.getByText('# 제목')).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Wrap' })).toBeInTheDocument()
  })

  it('도는 실행의 Files 는 끝난 뒤에 올라온다고 적는다', async () => {
    stubProblem({
      problem: json({ code: 'not_found', message: '산출물이 없습니다' }, 404),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json(PROGRESS),
    })
    renderPage('/files')

    expect(await screen.findByText(tr('runs.filesTab.live'))).toBeInTheDocument()
  })
})

describe('ProblemPage server values (#747)', () => {
  it('Duration 칸에 같은 반복의 문제 결과로 낸 중앙값 막대를 단다', async () => {
    stubProblem({
      results: json([
        { ...RESULT, duration_seconds: 60 },
        { ...RESULT, task: 'terminal-bench/other', duration_seconds: 100 },
        { ...RESULT, task: 'terminal-bench/third', duration_seconds: null },
      ]),
    })
    renderPage()
    await arrived()

    expect(
      await screen.findByText(tr('runs.medianMeter.median', { value: '1m 20s' })),
    ).toBeInTheDocument()
  })

  it('걸린 초를 남기지 않은 결과뿐이면 Duration 막대를 두지 않는다', async () => {
    stubProblem({ results: json([RESULT]) })
    renderPage()
    await arrived()

    // Checked after the other repeat cells read results; those cells and the KPI share the same
    // results lookup.
    expect(await screen.findByRole('link', { name: '#1 resolved' })).toBeInTheDocument()
    expect(screen.getByText('1m 07s')).toBeInTheDocument()
    expect(screen.queryByText(/^이 실행의 중앙값 \d/)).not.toBeInTheDocument()
  })
})

describe('ProblemPage 테스트 실패 안내 (#835)', () => {
  const TESTS_FAILED = {
    ...PROBLEM,
    reward: 0,
    resolved: false,
    tests: [{ name: 'test_outputs.py::test_about_file', status: 'failed', duration_ms: 0.65 }],
  }
  // Any count, so the cases without the notice cannot pass on a count that differs.
  const notice = () => trPattern('trace.explorer.testsFailed', { count: /\d+/ })

  it('예외 없이 테스트에서만 실패한 문제는 Trace 맨 위에 안내한다', async () => {
    stubProblem({
      problem: json(TESTS_FAILED),
      results: json([{ ...RESULT, reward: 0, resolved: false }]),
      trace: json(TRACE),
    })
    renderPage('/trace')

    expect(await screen.findByText(notice())).toBeInTheDocument()
  })

  it('예외로 끝난 문제에는 안내하지 않는다', async () => {
    stubProblem({
      problem: json({
        ...TESTS_FAILED,
        exception: true,
        exception_type: 'AgentTimeoutError',
        exception_message: 'timed out',
      }),
      results: json([{ ...RESULT, reward: 0, resolved: false, exception: true }]),
      trace: json(TRACE),
    })
    renderPage('/trace')

    expect(await screen.findAllByText('coding-agent')).not.toHaveLength(0)
    expect(screen.queryByText(notice())).not.toBeInTheDocument()
  })

  it('채점을 마친 trial 이어도 실행이 도는 중이면 안내하지 않는다', async () => {
    stubProblem({
      problem: json(TESTS_FAILED),
      run: json({ ...RUN, status: 'running', finished_at: null }),
      progress: json({
        ...PROGRESS,
        trials: [{ ...PROGRESS.trials[0], phase: 'done', reward: 0 }],
      }),
      trace: json(TRACE),
    })
    renderPage('/trace')

    expect(await screen.findAllByText('coding-agent')).not.toHaveLength(0)
    expect(screen.queryByText(notice())).not.toBeInTheDocument()
  })

  it('실패한 테스트가 없는 실패에는 안내하지 않는다', async () => {
    stubProblem({
      problem: json({ ...TESTS_FAILED, tests: [] }),
      results: json([{ ...RESULT, reward: 0, resolved: false }]),
      trace: json(TRACE),
    })
    renderPage('/trace')

    expect(await screen.findAllByText('coding-agent')).not.toHaveLength(0)
    expect(screen.queryByText(notice())).not.toBeInTheDocument()
  })

  it('해결된 문제에는 실패한 테스트가 있어도 안내하지 않는다', async () => {
    stubProblem({
      problem: json({ ...TESTS_FAILED, reward: 1, resolved: true }),
      trace: json(TRACE),
    })
    renderPage('/trace')

    expect(await screen.findAllByText('coding-agent')).not.toHaveLength(0)
    expect(screen.queryByText(notice())).not.toBeInTheDocument()
  })
})
