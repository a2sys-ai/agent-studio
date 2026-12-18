import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { components } from '@/api/generated'
import type { CompareReport } from '@/api/queries/compareReports'
import type { Experiment } from '@/api/queries/experiments'
import type { CompareRequest } from '@/api/queries/insights'
import type { RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { CompareTab } from '@/routes/experiments/compare/CompareTab'
import { makeRun } from '@/test/runs'
import { REVIEWBENCH } from '@/test/scoring'
import { tr, trPattern } from '@/test/tr'

type StatsRequest = components['schemas']['StatsRequest']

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

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

/** One Run with a status per repeat; a later `day` means a later start. */
function variant(name: string, day: number, statuses: RunSummary['status'][]) {
  return statuses.map((status, index) =>
    makeRun({
      run_id: `${name}-${index}`,
      variant_id: `v-${name}`,
      experiment_id: 'x1',
      agent_ref: name,
      status,
      started_at: `2026-11-${String(day).padStart(2, '0')}T0${index}:00:00`,
    }),
  )
}

/** With `repeats`, each delta is Limited without an interval. */
function compared(request: CompareRequest, repeats: number | null) {
  const metric = { value: 0.5, observed: 1, planned: 1 }
  const limited = {
    axes: {},
    success_delta: {
      value: 0.1,
      tasks: 1,
      low: null,
      high: null,
      level: 0.95,
      verdict: 'limited',
      ...deltaScope,
    },
    trial_metrics: {},
  }
  const better = {
    ...limited,
    success_delta: {
      value: 0.1,
      tasks: 1,
      low: 0.05,
      high: 0.15,
      level: 0.95,
      verdict: 'better',
      ...deltaScope,
    },
  }
  const contrast = contrastBetter ? better : limited
  return {
    comparable: true,
    reason: null,
    tasks_in_scope: 1,
    excluded_tasks: [],
    tasks: [],
    conditions: [],
    resamples: 10000,
    seed: 294,
    groups: request.groups.map((group) => ({
      name: group.name,
      run_ids: group.run_ids,
      in_progress: [],
      fetch_failed: [],
      withheld: [],
      success_rate: metric,
      trial_metrics: [],
      success_std: null,
      runs: Array.from({ length: repeats ?? 0 }, (_, index) => ({
        id: `00000000-0000-0000-0000-${String(index).padStart(12, '0')}`,
        run_id: `${group.name}-${index}`,
        run_name: null,
        success_rate: 0.5,
      })),
      contrasts: request.groups.map(() => (repeats === null ? null : contrast)),
    })),
  }
}

/** 0.25, to tell own stats apart from the compare response (0.5). */
function ownStats(request: StatsRequest) {
  return request.groups.map((group) => ({
    name: group.name,
    run_ids: group.run_ids,
    in_progress: [],
    fetch_failed: [],
    withheld: [],
    success_rate: { value: 0.25, observed: 1, planned: 1 },
    trial_metrics: [],
    success_std: null,
    runs: [],
  }))
}

let runs: RunSummary[] = []
let requests: CompareRequest[] = []
let exports: (CompareRequest & { baseline: number | null })[] = []
let exportFails = false
let statsRequests: StatsRequest[] = []
let candidates: RunSummary[] = []
let reports: CompareReport[] = []
let patches: Partial<CompareReport>[] = []
let statsFails = false
let compareFails = false
let runsFail = false
let limitedRepeats: number | null = null
let contrastBetter = false
/** The two rates the server sends when it narrows a delta to shared tasks. */
let deltaScope: { scope_success: number; scope_base_success: number } | null = null

/** A report with two groups, r8 (Baseline) and r7. */
function savedReport(overrides: Partial<CompareReport> = {}): CompareReport {
  return {
    id: 'rep-1',
    experiment_id: 'x1',
    title: '저장한 비교',
    question: '',
    primary_metric: 'success_rate',
    groups: [
      { name: 'agent-prototype @ r8 · solar-open2', run_ids: ['id-r8-0'] },
      { name: 'agent-prototype @ r7 · solar-open2', run_ids: ['id-r7-0'] },
    ],
    base_group: 0,
    description: '',
    task_filter: 'runs',
    creator: 'owner',
    created_at: '2026-11-07T00:00:00',
    updated_at: '2026-11-07T00:00:00',
    ...overrides,
  }
}

beforeEach(() => {
  // Eight finished Runs, day 1 the earliest, and one whose repeats all failed or stopped.
  runs = [
    ...[1, 2, 3, 4, 5, 6, 7, 8].flatMap((day) => variant(`r${day}`, day, ['completed'])),
    ...variant('broken', 9, ['failed', 'stopped']),
  ]
  requests = []
  exports = []
  exportFails = false
  statsRequests = []
  candidates = []
  reports = []
  patches = []
  statsFails = false
  compareFails = false
  runsFail = false
  limitedRepeats = null
  contrastBetter = false
  deltaScope = null
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const path = new URL(request.url).pathname
      if (path === '/api/runs')
        return runsFail
          ? json({ code: 'forbidden', message: 'no runs', request_id: 'r' }, 403)
          : json(runs)
      if (path === '/api/experiments') return json([EXPERIMENT])
      if (path === '/api/experiments/x1/compare-candidates') return json(candidates)
      if (path === '/api/insights/compare-reports') return json(reports)
      if (path.startsWith('/api/insights/compare-reports/') && request.method === 'PATCH') {
        const body = (await request.json()) as Partial<CompareReport>
        patches.push(body)
        reports = reports.map((report) => ({ ...report, ...body }))
        return json(reports[0])
      }
      if (path === '/api/task-sets') return json([])
      if (path === '/api/datasets') return json([])
      if (path === '/api/insights/compare/stats') {
        const body = (await request.json()) as StatsRequest
        statsRequests.push(body)
        if (statsFails)
          return json({ code: 'not_found', message: 'Run not found.', request_id: 'r' }, 404)
        return json(ownStats(body))
      }
      if (path === '/api/insights/compare/summary.xlsx') {
        exports.push(await request.json())
        if (exportFails)
          return json({ code: 'internal', message: 'Export failed.', request_id: 'r' }, 500)
        return new Response('xlsx', {
          headers: { 'content-disposition': `attachment; filename*=UTF-8''compare.xlsx` },
        })
      }
      if (path === '/api/insights/compare') {
        const body = (await request.json()) as CompareRequest
        requests.push(body)
        if (compareFails)
          return json({ code: 'not_found', message: 'Compare failed.', request_id: 'r' }, 404)
        return json(compared(body, limitedRepeats))
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${path}`)
    }),
  )
})

function renderTab() {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <CompareTab experiment={EXPERIMENT} />
    </QueryClientProvider>,
  )
}

/** Summary rows without the header and Add group rows. */
async function summaryRows() {
  const table = (await screen.findAllByRole('table'))[0]
  return within(table)
    .getAllByRole('row')
    .slice(1)
    .filter((row) => within(row).queryAllByRole('checkbox').length > 0)
}

function rowOf(rows: HTMLElement[], ref: string) {
  return rows.find((row) => within(row).queryByText(new RegExp(`@ ${ref} ·`)))!
}

describe('CompareTab', () => {
  it('says the run list failed instead of no runs when /api/runs fails', async () => {
    runsFail = true
    renderTab()

    expect(await screen.findByText(tr('experiments.compareTab.runsLoadFailed'))).toBeInTheDocument()
    expect(screen.getByText('no runs')).toBeInTheDocument()
    expect(screen.queryByText(tr('experiments.compareTab.noRuns'))).not.toBeInTheDocument()
  })

  it('says no runs once the run list arrived without this experiment', async () => {
    runs = []
    renderTab()

    expect(await screen.findByText(tr('experiments.compareTab.noRuns'))).toBeInTheDocument()
  })

  it('checks the latest six runs including the baseline', async () => {
    renderTab()

    expect(await screen.findByText(/비교 6\/6/)).toBeInTheDocument()
    const rows = await summaryRows()
    const checked = rows.filter(
      (row) => within(row).getByRole('checkbox').getAttribute('data-state') === 'checked',
    )
    expect(checked.map((row) => within(row).getByText(/@ r\d ·/).textContent)).toEqual([
      'agent-prototype @ r8 · solar-open2',
      'agent-prototype @ r7 · solar-open2',
      'agent-prototype @ r6 · solar-open2',
      'agent-prototype @ r5 · solar-open2',
      'agent-prototype @ r4 · solar-open2',
      'agent-prototype @ r3 · solar-open2',
    ])
    expect(within(rows[0]).getByText('Baseline')).toBeInTheDocument()
    expect(requests.at(-1)?.groups).toHaveLength(6)
  })

  it('shows only the difference on a Limited row and keeps the rule in the Success header tip', async () => {
    limitedRepeats = 2
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    const row = rowOf(rows, 'r7')
    expect(row).toHaveTextContent('+10.0%p')
    expect(within(row).queryByRole('button', { name: 'Limited' })).not.toBeInTheDocument()
    expect(screen.getByRole('img', { name: /반복이 5회 미만이거나/ })).toBeInTheDocument()
  })

  it('연속 점수 비교는 제목이 Score 이고 차이를 %p 대신 데이터셋 단위로 적는다', async () => {
    limitedRepeats = 2
    runs = runs.map((run) => ({ ...run, mean_scored: true, scoring: REVIEWBENCH }))
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    const row = rowOf(rows, 'r7')
    expect(row).toHaveTextContent('+10.0')
    expect(row).not.toHaveTextContent('%p')
    expect(screen.getByRole('columnheader', { name: /^Score/ })).toBeInTheDocument()
    const tip = screen.getByRole('img', { name: /반복이 5회 미만이거나/ })
    expect(tip.getAttribute('aria-label')).toContain('한쪽 반복의 점수가 모두 같을 때')
    expect(tip.getAttribute('aria-label')).not.toContain('성공률')
    const why = within(row).getByTitle(trPattern('experiments.compareLabels.limitedScore'))
    expect(why.title).toContain('한쪽 반복의 점수가 모두 같거나')
    expect(why.title).not.toContain('성공률')
  })

  it('closes an open calculation when a refetch leaves that row without an interval', async () => {
    limitedRepeats = 2
    contrastBetter = true
    const user = userEvent.setup()
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    await user.click(within(rowOf(rows, 'r7')).getByRole('button', { name: 'Better' }))
    expect(await screen.findByText(/Success rate 계산/)).toBeInTheDocument()

    contrastBetter = false
    await user.click(within(rowOf(rows, 'r3')).getByRole('checkbox'))

    await waitFor(() => expect(screen.queryByText(/Success rate 계산/)).not.toBeInTheDocument())
    expect(
      within(rowOf(await summaryRows(), 'r7')).queryByRole('button', { name: 'Better' }),
    ).toBeNull()
  })

  it('writes the difference with the rates of the shared tasks when the server narrowed it (#1044)', async () => {
    limitedRepeats = 2
    contrastBetter = true
    deltaScope = { scope_success: 0.7, scope_base_success: 0.6 }
    const user = userEvent.setup()
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    await user.click(within(rowOf(rows, 'r7')).getByRole('button', { name: 'Better' }))

    // The formula uses the rates of the delta's scope, not the group value (50.0%).
    expect(await screen.findByText(/Δ = p − p_base = 70\.0% − 60\.0%/)).toBeInTheDocument()
    expect(
      screen.getByText(trPattern('experiments.summaryTable.narrowedFormula', { count: 1 })),
    ).toBeInTheDocument()
  })

  it('says on the row which tasks a narrowed Limited difference counts (#1044)', async () => {
    limitedRepeats = 1
    deltaScope = { scope_success: 1, scope_base_success: 1 }
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    // Without an interval there is no calculation panel, so the row states the scope.
    expect(within(rowOf(rows, 'r7')).getByText(/차이는 1개 Task 기준/)).toHaveTextContent(
      /100% 대 100%/,
    )
    expect(within(rowOf(rows, 'r8')).queryByText(/차이는/)).toBeNull()
  })

  it('disables the unchecked rows once six are checked', async () => {
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    for (const ref of ['r2', 'r1']) {
      const box = within(rowOf(rows, ref)).getByRole('checkbox')
      expect(box).toBeDisabled()
      expect(box).toHaveAccessibleName('비교는 6개까지입니다')
    }
  })

  it('shows the own values of the unchecked runs without asking again on a toggle', async () => {
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    for (const ref of ['r2', 'r1']) {
      const row = rowOf(rows, ref)
      expect(await within(row).findByText('25%')).toBeInTheDocument()
      expect(within(row).getByText(tr('experiments.summaryTable.outside'))).toBeInTheDocument()
    }
    expect(within(rowOf(rows, 'r3')).getByText('50%')).toBeInTheDocument()
    expect(statsRequests).toHaveLength(1)
    expect(statsRequests[0].groups).toHaveLength(8)

    await userEvent.click(within(rowOf(rows, 'r3')).getByRole('checkbox'))
    await userEvent.click(within(rowOf(rows, 'r2')).getByRole('checkbox'))

    expect(await within(rowOf(rows, 'r3')).findByText('25%')).toBeInTheDocument()
    expect(await within(rowOf(rows, 'r2')).findByText('50%')).toBeInTheDocument()
    expect(statsRequests).toHaveLength(1)
  })

  it('shows an error and no own values when the own-value request fails', async () => {
    statsFails = true
    renderTab()
    await screen.findByText(/비교 6\/6/)

    expect(await screen.findByText('Run not found.')).toBeInTheDocument()
    const rows = await summaryRows()
    expect(within(rowOf(rows, 'r2')).queryByText('25%')).not.toBeInTheDocument()
  })

  it('does not fall back to the own value of a checked row when the comparison fails', async () => {
    compareFails = true
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const rows = await summaryRows()
    expect(await within(rowOf(rows, 'r2')).findByText('25%')).toBeInTheDocument()
    expect(within(rowOf(rows, 'r3')).queryByText('25%')).not.toBeInTheDocument()
  })

  it('shows the own value of the baseline when it is the only checked run', async () => {
    renderTab()
    await screen.findByText(/비교 6\/6/)

    await userEvent.click(screen.getByRole('checkbox', { name: '최신 6개 비교' }))

    expect(await screen.findByText(/비교 1\/6/)).toBeInTheDocument()
    const base = rowOf(await summaryRows(), 'r8')
    expect(await within(base).findByText('25%')).toBeInTheDocument()
    expect(within(base).queryByText(tr('experiments.summaryTable.outside'))).not.toBeInTheDocument()
  })

  it('never unchecks the baseline', async () => {
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const base = within(rowOf(await summaryRows(), 'r8')).getByRole('checkbox')
    expect(base).toHaveAccessibleName(tr('experiments.compareSelection.baselineAlways'))
    await userEvent.click(base)
    expect(base).toHaveAttribute('data-state', 'checked')

    await userEvent.click(screen.getByRole('checkbox', { name: '최신 6개 비교' }))

    expect(await screen.findByText(/비교 1\/6/)).toBeInTheDocument()
    expect(within(rowOf(await summaryRows(), 'r8')).getByRole('checkbox')).toHaveAttribute(
      'data-state',
      'checked',
    )
  })

  it('leaves out runs whose repeats all failed or stopped and counts them', async () => {
    renderTab()

    expect(
      await screen.findByText(
        tr('experiments.compareTab.summaryCount', { runs: 8, checked: 6, max: 6 }) +
          tr('experiments.compareTab.hiddenRuns', { count: 1 }),
      ),
    ).toBeInTheDocument()
    const rows = await summaryRows()
    expect(rows).toHaveLength(8)
    expect(screen.queryByText(/@ broken ·/)).not.toBeInTheDocument()
  })

  it('shows how many repeats of a run were left out of the comparison (#1044)', async () => {
    // Of r9's five repeats, the Job of the second failed and the fourth failed on an ungraded trial.
    const r9 = variant('r9', 10, ['completed', 'failed', 'completed', 'failed', 'completed'])
    r9[3] = { ...r9[3], ungraded_trials: 1 }
    runs = [...runs, ...r9]
    renderTab()

    const rows = await summaryRows()
    expect(within(rowOf(rows, 'r9')).getByText(/5\/5 repeats · 1 not counted/)).toBeInTheDocument()
    await waitFor(() =>
      expect(requests.at(-1)?.groups[0].run_ids).toEqual([
        'id-r9-0',
        'id-r9-2',
        'id-r9-3',
        'id-r9-4',
      ]),
    )
    expect(within(rowOf(rows, 'r8')).queryByText(/not counted/)).toBeNull()
  })

  it('opens a saved report with its task filter and sends the filter on Update report', async () => {
    reports = [savedReport({ task_filter: 'repeats' })]
    renderTab()
    await openReport()

    await userEvent.click(screen.getByRole('tab', { name: 'By task' }))
    expect(screen.getByRole('radio', { name: /Different across repeats/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )

    await userEvent.click(screen.getByRole('radio', { name: /^All tasks/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Update report' }))

    await vi.waitFor(() => expect(patches.at(-1)?.task_filter).toBe('all'))
  })

  it('blocks Update report while fewer than two runs are checked', async () => {
    reports = [savedReport()]
    renderTab()
    await openReport()
    const update = screen.getByRole('button', { name: 'Update report' })
    expect(update).toBeEnabled()

    await userEvent.click(within(rowOf(await summaryRows(), 'r7')).getByRole('checkbox'))

    expect(update).toBeDisabled()
  })

  it('asks before dropping a report being written, changes in Edit runs or runs picked in Add group', async () => {
    runs = [...runs, ...variant('twice', 10, ['completed', 'completed'])]
    candidates = [
      makeRun({ run_id: 'other', variant_id: 'v-other', experiment_id: 'x2', agent_ref: 'other' }),
    ]
    renderTab()
    await screen.findByText(/비교 6\/6/)
    const discard = async (dialog: HTMLElement) => {
      await userEvent.click(within(dialog).getByRole('button', { name: 'Discard' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    }

    await userEvent.click(screen.getByRole('button', { name: 'Save report' }))
    let dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Title'), '메모')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(within(dialog).getByRole('button', { name: 'Keep editing' })).toBeInTheDocument()
    await discard(dialog)

    await userEvent.click(
      within(rowOf(await summaryRows(), 'twice')).getByRole('button', { name: 'Row actions' }),
    )
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Edit runs' }))
    dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getAllByRole('checkbox')[0])
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(
      within(dialog).getByText(tr('experiments.discardFooter.unsavedWarning')),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Keep editing' })).toBeInTheDocument()
    await discard(dialog)

    // Add group needs a free slot.
    await userEvent.click(within(rowOf(await summaryRows(), 'r4')).getByRole('checkbox'))
    await userEvent.click(await screen.findByRole('button', { name: 'Add group' }))
    dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('checkbox'))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(within(dialog).getByRole('button', { name: 'Keep editing' })).toBeInTheDocument()
  })

  it('shows the report author as a short name', async () => {
    reports = [savedReport({ creator: 'sh.lee@example.com' })]
    renderTab()
    await openReport()

    expect(screen.getByText(/^sh\.lee · /)).toBeInTheDocument()
    expect(screen.queryByText(/sh\.lee@example\.com/)).not.toBeInTheDocument()
  })

  it('renders the Notes of a saved report as Markdown without running raw HTML (#950)', async () => {
    reports = [
      savedReport({
        description: [
          '## 참고',
          '',
          '- [결과](https://example.com/result)',
          '- [bad](javascript:alert(1))',
          '',
          '<script>window.notesRan = true</script>',
        ].join('\n'),
      }),
    ]
    renderTab()
    await openReport()

    expect(screen.getByRole('heading', { name: '참고' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '결과' })).toHaveAttribute(
      'href',
      'https://example.com/result',
    )
    expect(screen.getByText('bad').closest('a')?.getAttribute('href') ?? '').toBe('')
    expect(screen.getByText(/<script>window\.notesRan = true<\/script>/)).toBeInTheDocument()
    expect(document.querySelector('script')).toBeNull()
    expect((window as { notesRan?: boolean }).notesRan).toBeUndefined()
  })

  it('gives Summary cells no vertical padding of their own', async () => {
    renderTab()
    await screen.findByText(/비교 6\/6/)

    const table = (await screen.findAllByRole('table'))[0]
    for (const td of within(table).getAllByRole('cell'))
      expect(td.className).not.toContain('py-2.5')
  })

  it('lets the Add group search fill its cell and the candidate list grow', async () => {
    candidates = [
      makeRun({ run_id: 'other', variant_id: 'v-other', experiment_id: 'x2', agent_ref: 'other' }),
    ]
    renderTab()
    await screen.findByText(/비교 6\/6/)
    await userEvent.click(within(rowOf(await summaryRows(), 'r3')).getByRole('checkbox'))
    await userEvent.click(await screen.findByRole('button', { name: 'Add group' }))
    const dialog = await screen.findByRole('dialog')

    expect(within(dialog).getByRole('searchbox').closest('[data-slot="search-input"]')).toHaveClass(
      'w-full',
    )
    const list = within(dialog).getByRole('checkbox').closest('.divide-y')!
    expect(list.className).not.toMatch(/max-h|overflow-y/)
    // A long list scrolls inside the dialog body, which stays within the viewport.
    expect(dialog).toHaveClass('max-h-[calc(100dvh-2rem)]', 'flex-col')
    expect(list.closest('form')).toHaveClass('overflow-y-auto')
  })

  it('says an Add group candidate recorded no LLM calls by the same rule as Not recorded (#747)', async () => {
    const candidate = (name: string, recorded: boolean, status: RunSummary['status']) =>
      makeRun({
        run_id: name,
        variant_id: `v-${name}`,
        experiment_id: 'x2',
        agent_ref: name,
        status,
        llm_calls_recorded: recorded,
      })
    candidates = [
      candidate('old', false, 'completed'),
      candidate('new', true, 'completed'),
      candidate('live', false, 'running'),
    ]
    renderTab()
    await screen.findByText(/비교 6\/6/)
    // Add group needs a free slot.
    await userEvent.click(within(rowOf(await summaryRows(), 'r3')).getByRole('checkbox'))
    await userEvent.click(await screen.findByRole('button', { name: 'Add group' }))
    const dialog = await screen.findByRole('dialog')

    const noteOf = (ref: string) =>
      within(dialog)
        .getByText(new RegExp(`@ ${ref} ·`))
        .closest('label')!.textContent
    expect(noteOf('old')).toContain('시작 · LLM 호출·tool 이름별 수 기록 없음')
    expect(noteOf('new')).not.toContain('기록 없음')
    expect(noteOf('live')).not.toContain('기록 없음')
  })

  it('lets the Saved reports select grow to its label', async () => {
    reports = [savedReport()]
    renderTab()
    const trigger = await screen.findByRole('combobox', { name: 'Saved reports' })
    expect(trigger.parentElement).not.toHaveClass('max-w-[300px]')
  })

  it('puts the only-picked switch before its label in Edit runs', async () => {
    runs = [...runs, ...variant('twice', 10, ['completed', 'completed'])]
    renderTab()
    await screen.findByText(/비교 6\/6/)
    await userEvent.click(
      within(rowOf(await summaryRows(), 'twice')).getByRole('button', { name: 'Row actions' }),
    )
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Edit runs' }))
    const dialog = await screen.findByRole('dialog')

    const toggle = within(dialog).getByRole('switch')
    const label = within(dialog).getByText(tr('experiments.editRuns.onlyPicked'))
    expect(toggle.compareDocumentPosition(label) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})

describe('Summary export', () => {
  // Screen tests run in Korean, so the name is the Korean translation.
  const EXPORT = /^비교한 Run \d+개를 Excel\(\.xlsx\)로 내보냅니다$/

  function stubSave() {
    // jsdom has neither function.
    URL.createObjectURL = () => 'blob:x'
    URL.revokeObjectURL = () => {}
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  }

  it('posts the checked runs in row order with the baseline, from the Baseline line', async () => {
    stubSave()
    const user = userEvent.setup()
    renderTab()
    await screen.findByText(/비교 6\/6/)
    await user.click(within(rowOf(await summaryRows(), 'r6')).getByRole('checkbox'))

    const button = await screen.findByRole('button', {
      name: '비교한 Run 5개를 Excel(.xlsx)로 내보냅니다',
    })
    // The button follows Refresh on the line that names the Baseline, above the table.
    expect(screen.getByRole('button', { name: 'Refresh' }).parentElement).toContainElement(button)
    await user.click(button)

    await waitFor(() => expect(exports).toHaveLength(1))
    expect(exports[0].baseline).toBe(0)
    expect(exports[0].groups.map((group) => group.run_ids)).toEqual(
      ['r8', 'r7', 'r5', 'r4', 'r3'].map((ref) => [`id-${ref}-0`]),
    )
    expect(exports[0].groups).toEqual(requests.at(-1)?.groups)
  })

  it('is the only export button of the Compare tab, whichever view is open', async () => {
    renderTab()
    await screen.findByText(/비교 6\/6/)

    for (const view of ['By task', 'Stability', 'Model × Agent ref', 'Conditions']) {
      await userEvent.click(screen.getByRole('tab', { name: view }))
      expect(await screen.findAllByRole('button', { name: EXPORT })).toHaveLength(1)
    }
  })

  it('exports a saved report with its groups and baseline', async () => {
    stubSave()
    reports = [savedReport()]
    renderTab()
    await openReport()

    await userEvent.click(await screen.findByRole('button', { name: EXPORT }))

    await waitFor(() => expect(exports).toHaveLength(1))
    expect(exports[0].groups).toEqual(savedReport().groups)
    expect(exports[0].baseline).toBe(savedReport().base_group)
  })

  it('exports without differences when the report has no baseline', async () => {
    stubSave()
    reports = [savedReport({ base_group: null })]
    renderTab()
    await openReport()

    const line = screen.getByText(trPattern('experiments.compareTab.noBaseline')).parentElement!
    await userEvent.click(within(line).getByRole('button', { name: EXPORT }))

    await waitFor(() => expect(exports).toHaveLength(1))
    expect(exports[0].baseline).toBeNull()
  })

  it('has no export button while fewer than two runs are checked', async () => {
    renderTab()
    await screen.findByText(/비교 6\/6/)

    await userEvent.click(screen.getByRole('checkbox', { name: '최신 6개 비교' }))

    expect(await screen.findByText(/비교 1\/6/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: EXPORT })).not.toBeInTheDocument()
  })

  it('shows the download error dialog when the export fails', async () => {
    stubSave()
    exportFails = true
    renderTab()
    await screen.findByText(/비교 6\/6/)

    await userEvent.click(await screen.findByRole('button', { name: EXPORT }))

    expect(await screen.findByRole('dialog')).toHaveTextContent('Export failed.')
  })
})

async function openReport() {
  await userEvent.click(await screen.findByRole('combobox', { name: 'Saved reports' }))
  await userEvent.click(await screen.findByRole('option', { name: /저장한 비교/ }))
  await screen.findByRole('button', { name: 'Update report' })
}
