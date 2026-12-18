import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Agent, Runtime, SharedAgent } from '@/api/queries/agents'
import type { CompareReport } from '@/api/queries/compareReports'
import type { Experiment } from '@/api/queries/experiments'
import type { RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { DISABLED_REASON } from '@/lib/access'
import { ExperimentPage } from '@/routes/experiments/ExperimentPage'
import { makeRun } from '@/test/runs'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trPattern } from '@/test/tr'

const EXPERIMENT: Experiment = {
  id: 'x1',
  name: 'evolve30',
  description: '프롬프트 변경이 성공률을 올리는가',
  owner: 'owner@example.com',
  owner_email: 'owner@example.com',
  visibility: 'public',
  editors: [],
  can: ['view', 'run', 'edit', 'delete_run', 'delete', 'manage_access', 'transfer'],
  notify: true,
  slack_channel: '#bench-runs',
  created_at: '2026-11-01T00:00:00',
}

const AGENT: Agent = {
  id: 'a1',
  experiment_id: 'x1',
  name: 'rsi-coder',
  runtime: 'mini-swe-agent',
  repo: '',
  branch: '',
  package_dir: '',
  entry_file: '',
  description: '',
  labels: [],
  creator: 'owner@example.com',
  created_at: '2026-11-01T00:00:00',
  archived_at: null,
  run_count: 1,
} as Agent

const RUNTIMES = [
  { name: 'mini-swe-agent', requires_repo: false, takes_version: true, takes_entry_file: false },
  { name: 'terminus-2', requires_repo: false, takes_version: false, takes_entry_file: false },
] as Runtime[]

const OTHER = {
  experiment_id: 'x9',
  experiment_name: 'router-lab',
  run_count: 2,
  archived_at: null,
}
const HERE = { experiment_id: 'x1', experiment_name: 'evolve30', run_count: 1, archived_at: null }

function sharedAgent(id: string, name: string, links: SharedAgent['links']): SharedAgent {
  return {
    id,
    name,
    runtime: 'mini-swe-agent',
    repo: '',
    branch: '',
    creator: 'owner@example.com',
    links,
  }
}

const ARCHIVED: Agent = {
  ...AGENT,
  id: 'a3',
  name: 'hj-harness',
  archived_at: '2026-11-04T00:00:00',
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

let runs: RunSummary[] = []
let deleteStatus = 204
let agentStatus = 201
let agentPosts = 0
let deleted = false
let shared: SharedAgent[] = []
let active: Agent[] = []
let archived: Agent[] = []
let linkRefusal: { status: number; detail: unknown } | null = null
let sharedStatus = 200
let experiment = EXPERIMENT
let reports: CompareReport[] = []
let reportsStatus = 200
let runsStatus = 200
// Requests to these paths get no answer, to see the screen before the lookup finishes.
let unanswered: string[] = []
let agentsStatus = 200
let archivedAgentsStatus = 200

beforeEach(() => {
  experiment = EXPERIMENT
  runs = [makeRun({ run_id: 'a', experiment_id: 'x1', agent_id: 'a1' })]
  deleteStatus = 204
  agentStatus = 201
  agentPosts = 0
  deleted = false
  linkRefusal = null
  sharedStatus = 200
  reports = []
  reportsStatus = 200
  runsStatus = 200
  unanswered = []
  agentsStatus = 200
  archivedAgentsStatus = 200
  active = [AGENT]
  archived = [ARCHIVED]
  shared = [
    sharedAgent('a1', 'rsi-coder', [HERE, OTHER]),
    sharedAgent('a2', 'support-triage', [OTHER]),
    sharedAgent('a3', 'hj-harness', [{ ...HERE, archived_at: '2026-11-04T00:00:00' }, OTHER]),
    sharedAgent('a4', 'pr-reviewer', [OTHER]),
  ]
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = new URL(request.url)
      const path = url.pathname
      if (unanswered.includes(path)) return new Promise<Response>(() => {})
      if (path === '/api/auth/me') return json(SIGNED_IN_ME)
      if (path === '/api/experiments/x1' && request.method === 'DELETE') {
        if (deleteStatus !== 204) return json({ code: 'conflict', message: 'busy' }, deleteStatus)
        deleted = true
        return new Response(null, { status: 204 })
      }
      if (path === '/api/experiments/x1') return json(experiment)
      if (path === '/api/experiments/x2')
        return json({ code: 'not_found', message: 'Experiment not found.' }, 404)
      if (path === '/api/experiments') return json([EXPERIMENT])
      if (path === '/api/runs')
        return runsStatus === 200
          ? json(runs)
          : json({ code: 'forbidden', message: 'no runs' }, runsStatus)
      if (path === '/api/runtimes') return json(RUNTIMES)
      if (path === '/api/experiments/x1/agents' && request.method === 'POST') {
        agentPosts += 1
        return agentStatus === 201
          ? json(AGENT, 201)
          : json({ code: 'conflict', message: 'Agent exists' }, agentStatus)
      }
      if (path === '/api/experiments/x1/agents') {
        if (agentsStatus !== 200) return json({ code: 'forbidden', message: 'no' }, agentsStatus)
        if (url.searchParams.get('archived') !== 'true') return json(active)
        return archivedAgentsStatus === 200
          ? json(archived)
          : json({ code: 'forbidden', message: 'no' }, archivedAgentsStatus)
      }
      if (path === '/api/agents')
        return sharedStatus === 200
          ? json(shared)
          : json({ code: 'forbidden', message: 'no access' }, sharedStatus)
      if (path === '/api/experiments/x1/agent-links' && request.method === 'POST') {
        if (linkRefusal)
          return json(
            { code: 'conflict', message: 'refused', detail: linkRefusal.detail },
            linkRefusal.status,
          )
        const { agent_ids: ids } = (await request.json()) as { agent_ids: string[] }
        const linked = ids.map((id) => ({
          ...AGENT,
          id,
          name: shared.find((a) => a.id === id)!.name,
          run_count: 0,
        }))
        active = [...active, ...linked]
        shared = shared.map((a) =>
          ids.includes(a.id) ? { ...a, links: [...a.links, { ...HERE, run_count: 0 }] } : a,
        )
        return json(linked, 201)
      }
      if (path === '/api/experiments/x1/agents/a3/restore' && request.method === 'POST') {
        archived = []
        active = [...active, { ...ARCHIVED, archived_at: null }]
        shared = shared.map((a) =>
          a.id === 'a3' ? { ...a, links: [{ ...HERE, archived_at: null }, OTHER] } : a,
        )
        return json({ ...ARCHIVED, archived_at: null })
      }
      if (path === '/api/insights/compare-reports')
        return reportsStatus === 200
          ? json(reports)
          : json({ code: 'forbidden', message: 'no reports' }, reportsStatus)
      if (path === '/api/task-sets') return json([])
      throw new Error(`stub 되지 않은 요청: ${request.method} ${path}`)
    }),
  )
})

function renderPage(path = '/experiments/x1') {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/experiments" element={<p>experiments list</p>} />
          <Route path="/experiments/:experimentId" element={<ExperimentPage />} />
          <Route path="/experiments/:experimentId/access" element={<ExperimentPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function openDialog(button: string) {
  renderPage()
  await screen.findByRole('heading', { name: 'evolve30' })
  await userEvent.click(screen.getByRole('button', { name: button }))
  return screen.findByRole('dialog')
}

describe('ExperimentPage', () => {
  it('counts both agent lists in the Agents heading once both arrive', async () => {
    renderPage()

    expect(
      await screen.findByText(tr('experiments.overviewTab.agentsSummary', { total: 2 })),
    ).toBeInTheDocument()
  })

  it('does not count the agents in the search row when only the archived list fails', async () => {
    active = Array.from({ length: 11 }, (_, i) => ({ ...AGENT, id: `a${i}`, name: `agent-${i}` }))
    archivedAgentsStatus = 403
    renderPage()
    await screen.findByRole('heading', { name: 'evolve30' })
    await screen.findAllByText(tr('common.loadFailure.withReason', { reason: 'no' }))

    expect(screen.getByText('– / –')).toBeInTheDocument()
    expect(screen.queryByText('11 / 11')).not.toBeInTheDocument()
  })

  it('does not count the agents in the Agents heading when only the archived list fails', async () => {
    archivedAgentsStatus = 403
    renderPage()
    await screen.findByRole('heading', { name: 'evolve30' })
    // The failure note replaces the loading rows only once both lists have answered.
    await screen.findAllByText(tr('common.loadFailure.withReason', { reason: 'no' }))

    expect(
      screen.getByText(tr('experiments.overviewTab.agentsSummary', { total: '–' })),
    ).toBeInTheDocument()
    expect(screen.queryByText('이 Experiment 에서 비교하는 agent · 1개')).not.toBeInTheDocument()
  })

  it('disables what the viewer cannot do and says why', async () => {
    experiment = { ...EXPERIMENT, can: ['view'] }
    renderPage()
    await screen.findByRole('heading', { name: 'evolve30' })

    const editorsOnly = tr('experiments.page.editorsOnly')
    const reasons = {
      'Add agent': editorsOnly,
      'Add runs': editorsOnly,
      Settings: editorsOnly,
      Delete: DISABLED_REASON.delete,
    }
    for (const [name, reason] of Object.entries(reasons)) {
      const button = screen.getByRole('button', { name })
      expect(button).toBeDisabled()
      expect(button).toHaveAttribute('title', reason)
    }
    expect(screen.getByText(trPattern('experiments.page.askOwner'))).toHaveTextContent(
      tr('experiments.page.askOwner').replace('<owner></owner>', 'owner@example.com'),
    )
    expect(
      screen.getByRole('link', { name: tr('experiments.page.viewAccess') }),
    ).toBeInTheDocument()
  })

  it('shows the Access tab and locks it for those who cannot manage access', async () => {
    const { unmount } = renderPage('/experiments/x1/access')
    expect(await screen.findByRole('tab', { name: 'Access' })).toHaveAttribute(
      'aria-selected',
      'true',
    )
    expect(screen.queryByText(DISABLED_REASON.manage_access!)).not.toBeInTheDocument()
    unmount()

    experiment = { ...EXPERIMENT, can: ['view'] }
    renderPage('/experiments/x1/access')
    expect(await screen.findByText(DISABLED_REASON.manage_access!)).toBeInTheDocument()
  })

  it('shows Page Not Found in place when the experiment id is unknown', async () => {
    renderPage('/experiments/x2')

    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })

  it('shows the owner, counts and the notify destination in the header', async () => {
    renderPage()
    await screen.findByRole('heading', { name: 'evolve30' })

    expect(screen.getByText('외 1명', { exact: false })).toHaveTextContent('owner 외 1명')
    expect(screen.getByText('1 run, 1 repeat')).toBeInTheDocument()
  })

  it('draws the progress ring on the running pill only while a repeat is running', async () => {
    runs = [makeRun({ run_id: 'q', experiment_id: 'x1', agent_id: 'a1', status: 'queued' })]
    const { unmount } = renderPage()
    await screen.findByRole('heading', { name: 'evolve30' })
    const pill = await vi.waitFor(() => {
      const el = document.querySelector('[data-slot="status-pill"]')
      expect(el).not.toBeNull()
      return el!
    })
    expect(pill).toHaveTextContent('running')
    expect(pill.querySelector('[data-slot="progress-ring"]')).toBeNull()
    unmount()

    runs = [makeRun({ run_id: 'r', experiment_id: 'x1', agent_id: 'a1', status: 'running' })]
    renderPage()
    await screen.findByRole('heading', { name: 'evolve30' })
    const live = await vi.waitFor(() => {
      const el = document.querySelector('[data-slot="status-pill"]')
      expect(el).not.toBeNull()
      return el!
    })
    expect(live.querySelector('[data-slot="progress-ring"]')).not.toBeNull()
  })

  it.each([
    ['before the agent lists answer', () => (unanswered = ['/api/experiments/x1/agents'])],
    ['when the agent lists fail', () => (agentsStatus = 403)],
  ])('does not count 0 agents in the Agents heading %s', async (_, hold) => {
    hold()
    renderPage()
    await screen.findByRole('heading', { name: 'evolve30' })

    expect(
      await screen.findByText(tr('experiments.overviewTab.agentsSummary', { total: '–' })),
    ).toBeInTheDocument()
    expect(screen.queryByText('이 Experiment 에서 비교하는 agent · 0개')).not.toBeInTheDocument()
  })

  it('lists the versions an agent ran newest first', async () => {
    runs = [
      makeRun({
        run_id: 'new',
        experiment_id: 'x1',
        agent_id: 'a1',
        agent_git_sha: 'bbbbbbb1111111111111111111111111111111111',
        started_at: '2026-11-03T00:00:00',
      }),
      makeRun({
        run_id: 'old',
        experiment_id: 'x1',
        agent_id: 'a1',
        agent_git_sha: 'aaaaaaa1111111111111111111111111111111111',
        started_at: '2026-11-01T00:00:00',
      }),
    ]
    renderPage()
    const name = await screen.findByRole('link', { name: 'rsi-coder' })

    expect(name.closest('tr')).toHaveTextContent('bbbbbbb, aaaaaaa')
  })

  it('refuses to delete while a run is unfinished and keeps the experiment', async () => {
    runs = [makeRun({ run_id: 'a', experiment_id: 'x1', status: 'running' })]
    const dialog = await openDialog('Delete')

    expect(within(dialog).getByText(tr('experiments.messages.unfinishedRuns'))).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeDisabled()
    expect(deleted).toBe(false)
  })

  it('says why when the server refuses the delete', async () => {
    deleteStatus = 409
    const dialog = await openDialog('Delete')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

    expect(
      await within(dialog).findByText(tr('experiments.messages.unfinishedRuns')),
    ).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })

  it('goes back to the list after deleting', async () => {
    const dialog = await openDialog('Delete')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

    expect(await screen.findByText('experiments list')).toBeInTheDocument()
    expect(deleted).toBe(true)
  })

  it('Settings opens with the caret in Name and no text selected', async () => {
    const dialog = await openDialog('Settings')
    const name = within(dialog).getByLabelText('Name') as HTMLInputElement

    expect(name).toHaveFocus()
    expect(name.selectionStart).toBe(name.selectionEnd)
  })

  it('Add agent Labels use the design-system chips-input spacing', async () => {
    const dialog = await openDialog('Add agent')
    const input = within(dialog).getByLabelText('Labels (optional)')

    expect(input).toHaveClass('h-[22px]', 'px-1.5')
    expect(input.parentElement).toHaveClass('gap-1', 'px-1')
  })

  it('shows the 409 reason on the Add agent error line', async () => {
    agentStatus = 409
    const dialog = await openDialog('Add agent')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'again')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Add agent' }))

    expect(
      await within(dialog).findByText(tr('experiments.agentDialogs.createConflict')),
    ).toBeInTheDocument()
  })

  it('counts the agents another experiment keeps when deleting', async () => {
    const dialog = await openDialog('Delete')

    expect(
      await within(dialog).findByText(
        trPattern('experiments.deleteDialog.agentCounts', {
          links: tr('experiments.deleteDialog.linkCount', { count: 2 }),
          unused: tr('experiments.deleteDialog.unusedAgentCount', { count: 0 }),
        }),
      ),
    ).toBeInTheDocument()
    expect(
      within(dialog).getByText(trPattern('experiments.deleteDialog.keptAgents', { count: 2 })),
    ).toBeInTheDocument()
  })

  it('keeps Delete disabled when the shared agent list fails to load', async () => {
    sharedStatus = 403
    const dialog = await openDialog('Delete')

    expect(
      await within(dialog).findByText(
        tr('experiments.deleteDialog.listFailed', { name: 'agent', message: 'no access' }),
      ),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeDisabled()
    expect(
      within(dialog).queryByText(trPattern('experiments.deleteDialog.linkCount', { count: /\d+/ })),
    ).not.toBeInTheDocument()
  })

  it('counts no reports and keeps Delete disabled until the report list arrives', async () => {
    unanswered = ['/api/insights/compare-reports']
    const dialog = await openDialog('Delete')

    expect(await within(dialog).findByText(/리포트 목록을 불러오는 중/)).toBeInTheDocument()
    expect(
      within(dialog).getByText(trPattern('experiments.deleteDialog.linkCount', { count: 2 })),
    ).toBeInTheDocument()
    expect(
      within(dialog).queryByText(trPattern('experiments.deleteDialog.reportCount', { count: 0 })),
    ).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeDisabled()
  })

  it('says the report list failed to load and keeps Delete disabled', async () => {
    reportsStatus = 403
    const dialog = await openDialog('Delete')

    expect(
      await within(dialog).findByText(
        tr('experiments.deleteDialog.listFailed', { name: '리포트', message: 'no reports' }),
      ),
    ).toBeInTheDocument()
    expect(within(dialog).queryByText(/리포트 0개/)).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeDisabled()
  })

  it('shows 리포트 0개 for an experiment without reports', async () => {
    const dialog = await openDialog('Delete')

    expect(
      await within(dialog).findByText(
        [
          tr('experiments.deleteDialog.runCounts', {
            runs: tr('experiments.deleteDialog.runCount', { count: 1 }),
            repeats: tr('experiments.deleteDialog.repeatCount', { count: 1 }),
            forks: tr('experiments.deleteDialog.forkCount', { count: 0 }),
          }),
          tr('experiments.deleteDialog.agentCounts', {
            links: tr('experiments.deleteDialog.linkCount', { count: 2 }),
            unused: tr('experiments.deleteDialog.unusedAgentCount', { count: 0 }),
          }),
          tr('experiments.deleteDialog.reportCount', { count: 0 }),
        ].join(', '),
      ),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeEnabled()
  })

  it('shows 리포트 2개 for an experiment with two reports', async () => {
    reports = [{ id: 'r1' }, { id: 'r2' }] as CompareReport[]
    const dialog = await openDialog('Delete')

    expect(await within(dialog).findByText(/, 리포트 2개$/)).toBeInTheDocument()
  })

  it('counts no runs and keeps Delete disabled until the run list arrives', async () => {
    unanswered = ['/api/runs']
    const dialog = await openDialog('Delete')

    expect(await within(dialog).findByText(/Run 목록을 불러오는 중/)).toBeInTheDocument()
    expect(within(dialog).getByText(/리포트 0개/)).toBeInTheDocument()
    expect(within(dialog).queryByText(/Run \d+개/)).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeDisabled()
  })

  it('says the run list failed to load and keeps Delete disabled', async () => {
    runsStatus = 403
    const dialog = await openDialog('Delete')

    expect(
      await within(dialog).findByText(
        tr('experiments.deleteDialog.listFailed', { name: 'Run', message: 'no runs' }),
      ),
    ).toBeInTheDocument()
    expect(within(dialog).queryByText(/Run \d+개/)).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeDisabled()
  })
})

async function openChooseExisting() {
  const dialog = await openDialog('Add agent')
  await userEvent.click(within(dialog).getByRole('radio', { name: 'Choose existing' }))
  return dialog
}

describe('Add agent', () => {
  it('keeps the New agent Name across a trip to Choose existing', async () => {
    const dialog = await openDialog('Add agent')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'my-harness')
    await userEvent.click(within(dialog).getByRole('radio', { name: 'Choose existing' }))
    await userEvent.click(within(dialog).getByRole('radio', { name: 'New agent' }))

    expect(within(dialog).getByLabelText('Name')).toHaveValue('my-harness')
  })

  it('stops the Name input at 50 characters', async () => {
    const dialog = await openDialog('Add agent')
    // Typing per character would rerender 51 times, so the field is pasted at once.
    await userEvent.click(within(dialog).getByLabelText('Name'))
    await userEvent.paste('a'.repeat(51))

    expect(within(dialog).getByLabelText('Name')).toHaveValue('a'.repeat(50))
  })

  it('disables Add agent for a name that starts with -', async () => {
    const dialog = await openDialog('Add agent')
    await userEvent.type(within(dialog).getByLabelText('Name'), '-a')

    expect(within(dialog).getByRole('button', { name: 'Add agent' })).toBeDisabled()
  })

  it('does not POST /api/experiments/{id}/agents when submitted before GET /api/agents answers', async () => {
    unanswered = ['/api/agents']
    const dialog = await openDialog('Add agent')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'fresh-agent{Enter}')

    expect(
      within(dialog).getByText(tr('experiments.agentDialogs.nameUncheckedLoading')),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Add agent' })).toBeDisabled()
    expect(agentPosts).toBe(0)
  })

  it('does not POST /api/experiments/{id}/agents when GET /api/agents failed', async () => {
    sharedStatus = 403
    const dialog = await openDialog('Add agent')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'fresh-agent')

    expect(
      await within(dialog).findByText(
        tr('experiments.agentDialogs.nameUncheckedFailed', { message: 'no access' }),
      ),
    ).toBeInTheDocument()
    await userEvent.type(within(dialog).getByLabelText('Name'), '{Enter}')
    expect(within(dialog).getByRole('button', { name: 'Add agent' })).toBeDisabled()
    expect(agentPosts).toBe(0)
  })

  it('points at Choose existing when the name is taken', async () => {
    const dialog = await openDialog('Add agent')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'support-triage')

    expect(
      await within(dialog).findByText(trPattern('experiments.agentDialogs.nameTaken')),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Add agent' })).toBeDisabled()
  })

  it('shows only the error, not the empty card, when the agent list fails in Choose existing', async () => {
    sharedStatus = 403
    const dialog = await openChooseExisting()

    expect(
      await within(dialog).findByText(
        tr('experiments.agentDialogs.listFailed', { message: 'no access' }),
      ),
    ).toBeInTheDocument()
    expect(
      within(dialog).queryByText(tr('experiments.agentDialogs.noneTitle')),
    ).not.toBeInTheDocument()
  })

  it('cannot tick an agent already in this experiment', async () => {
    const dialog = await openChooseExisting()
    const row = (await within(dialog).findByText('rsi-coder')).closest('div')!

    expect(within(row).getByRole('checkbox')).toBeDisabled()
    expect(row).toHaveTextContent(tr('experiments.agentDialogs.alreadyAdded'))
  })

  it('does not offer the built-in Claude Code agent', async () => {
    const dialog = await openChooseExisting()
    await within(dialog).findByText('support-triage')

    expect(within(dialog).getAllByRole('checkbox')).toHaveLength(shared.length)
    expect(within(dialog).queryByText(/Claude Code/)).not.toBeInTheDocument()
  })

  it('says so when no agent matches the search', async () => {
    const dialog = await openChooseExisting()
    await within(dialog).findByText('support-triage')
    await userEvent.type(
      within(dialog).getByLabelText(tr('experiments.agentDialogs.searchLabel')),
      'zzz',
    )

    expect(
      within(dialog).getByText(tr('experiments.agentDialogs.noMatchTitle')),
    ).toBeInTheDocument()
  })

  it('links two agents at once and says so above the Agents table', async () => {
    const dialog = await openChooseExisting()
    await userEvent.click(await within(dialog).findByLabelText(/support-triage/))
    await userEvent.click(within(dialog).getByLabelText(/pr-reviewer/))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Add 2 agents' }))

    expect(
      await screen.findByText('Agent 2개를 등록했습니다: support-triage, pr-reviewer'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(await screen.findByRole('link', { name: 'pr-reviewer' })).toBeInTheDocument()
  })

  it('turns a row linked in the meantime into a refusal and keeps the dialog', async () => {
    linkRefusal = { status: 409, detail: [{ agent_id: 'a2', reason: 'already_added' }] }
    const dialog = await openChooseExisting()
    await userEvent.click(await within(dialog).findByLabelText(/support-triage/))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Add agent' }))

    expect(
      await within(dialog).findByText(
        tr('experiments.agentDialogs.pickAlreadyAdded', { name: 'support-triage' }),
      ),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Add agent' })).toBeDisabled()
  })

  it('restores an archived link from its row and shows it without Archived', async () => {
    const dialog = await openChooseExisting()
    const row = (await within(dialog).findByText('hj-harness')).closest('div')!
    await userEvent.click(within(row).getByRole('button', { name: 'Restore' }))

    await vi.waitFor(() =>
      expect(row).toHaveTextContent(tr('experiments.agentDialogs.alreadyAdded')),
    )
    const name = screen.getByRole('link', { name: 'hj-harness', hidden: true })
    expect(name.closest('tr')).not.toHaveTextContent('Archived')
  })
})
