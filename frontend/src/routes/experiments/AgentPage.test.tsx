import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Agent, Runtime, SharedAgent } from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import type { RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { AgentPage } from '@/routes/experiments/AgentPage'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trPattern } from '@/test/tr'

const EXPERIMENT: Experiment = {
  id: 'x1',
  name: 'evolve30',
  description: '',
  owner: 'owner@example.com',
  owner_email: 'owner@example.com',
  visibility: 'public',
  editors: [],
  can: ['view', 'run', 'edit', 'delete_run', 'delete', 'manage_access', 'transfer'],
  notify: false,
  slack_channel: null,
  created_at: '2026-11-01T00:00:00',
}

const AGENT = {
  id: 'a1',
  experiment_id: 'x1',
  name: 'rsi-coder',
  runtime: 'mini-swe-agent',
  repo: 'example/coder',
  branch: 'main',
  package_dir: '',
  entry_file: '',
  description: '',
  labels: [],
  creator: 'owner@example.com',
  created_at: '2026-11-01T00:00:00',
  archived_at: null,
  run_count: 0,
} as Agent

const RUNTIMES = [
  { name: 'mini-swe-agent', requires_repo: true, takes_version: false, takes_entry_file: false },
] as Runtime[]

const LINK_HERE = {
  experiment_id: 'x1',
  experiment_name: 'evolve30',
  run_count: 0,
  archived_at: null,
}
const LINK_THERE = {
  experiment_id: 'x9',
  experiment_name: 'router-lab',
  run_count: 3,
  archived_at: '2026-11-04T00:00:00',
}

function sharedOf(links: SharedAgent['links']): SharedAgent[] {
  return [
    {
      id: 'a1',
      name: 'rsi-coder',
      runtime: 'mini-swe-agent',
      repo: 'example/coder',
      branch: 'main',
      creator: 'owner@example.com',
      links,
    },
  ]
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

let agent: Agent
let shared: SharedAgent[] = []
let runs: RunSummary[] = []
let deleteStatus = 204
let deleteForce: string | null = null
let restored = false
let sharedStatus = 200
// 'pending' 이면 Run 목록 요청에 답하지 않는다.
let runsMode: 'ok' | 'pending' | 'failed' = 'ok'

beforeEach(() => {
  agent = { ...AGENT }
  shared = sharedOf([LINK_HERE])
  sharedStatus = 200
  runsMode = 'ok'
  runs = []
  deleteStatus = 204
  deleteForce = null
  restored = false
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = new URL(request.url)
      const path = url.pathname
      if (path === '/api/auth/me') return json(SIGNED_IN_ME)
      if (path === '/api/experiments/x1') return json(EXPERIMENT)
      if (path === '/api/experiments/x1/agents/a1/restore' && request.method === 'POST') {
        restored = true
        return json({ ...agent, archived_at: null })
      }
      if (path === '/api/experiments/x1/agents/a1/commits') return json([])
      if (path === '/api/experiments/x1/agents/a1' && request.method === 'DELETE') {
        deleteForce = url.searchParams.get('force')
        if (deleteStatus !== 204) return json({ code: 'conflict', message: 'busy' }, deleteStatus)
        return new Response(null, { status: 204 })
      }
      if (path === '/api/experiments/x1/agents/a1') return json(agent)
      if (path === '/api/experiments/x1/agents/a2')
        return json({ code: 'not_found', message: 'Agent not found.' }, 404)
      if (path === '/api/runs') {
        if (runsMode === 'pending') return new Promise<Response>(() => {})
        if (runsMode === 'failed') return json({ code: 'forbidden', message: 'no runs' }, 403)
        return json(runs)
      }
      if (path === '/api/runtimes') return json(RUNTIMES)
      if (path === '/api/task-sets') return json([])
      if (path === '/api/agents')
        return sharedStatus === 200
          ? json(shared)
          : json({ code: 'forbidden', message: 'no access' }, sharedStatus)
      throw new Error(`stub 되지 않은 요청: ${request.method} ${path}`)
    }),
  )
})

function renderPage(path = '/experiments/x1/agents/a1') {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/experiments" element={<p>experiments list</p>} />
          <Route path="/experiments/:experimentId" element={<p>experiment overview</p>} />
          <Route path="/experiments/:experimentId/agents/:agentId" element={<AgentPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function openRemove() {
  renderPage()
  await screen.findByRole('heading', { name: 'rsi-coder' })
  await userEvent.click(screen.getByRole('button', { name: 'Remove' }))
  return screen.findByRole('dialog')
}

describe('AgentPage', () => {
  it('shows Page Not Found in place when the agent id is unknown', async () => {
    renderPage('/experiments/x1/agents/a2')

    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    expect(screen.queryByText('experiments list')).not.toBeInTheDocument()
  })

  it('shows the name, the identity line and the Meta rows', async () => {
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })

    expect(screen.getByText('mini-swe-agent · example/coder @ main')).toBeInTheDocument()
    const meta = screen.getByRole('heading', { name: 'Meta' }).closest('section')!
    expect(within(meta).getByText('runtime').nextElementSibling).toHaveTextContent('mini-swe-agent')
    expect(within(meta).getByText('repo').nextElementSibling).toHaveTextContent('example/coder')
    expect(within(meta).getByText('branch').nextElementSibling).toHaveTextContent('main')
    expect(
      within(meta).getByText(tr('experiments.agentPage.creator')).nextElementSibling,
    ).toHaveTextContent('owner')
  })

  it('lists every experiment using the agent with its runs in the Experiments section', async () => {
    shared = sharedOf([LINK_HERE, LINK_THERE])
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    const section = (await screen.findByRole('heading', { name: 'Experiments' })).closest(
      'section',
    )!

    expect(within(section).getByText('2곳에서 사용')).toBeInTheDocument()
    expect(within(section).getByText('evolve30').parentElement).toHaveTextContent(
      tr('experiments.agentPage.runCountCurrent', { count: 0 }),
    )
    const other = within(section).getByRole('link', { name: 'router-lab' })
    expect(other).toHaveAttribute('href', '/experiments/x9/agents/a1')
    expect(other.parentElement).toHaveTextContent('Archived')
    expect(other.parentElement).toHaveTextContent('실행 3건')
    expect(screen.getByText('외 Experiment 1곳에서 사용')).toBeInTheDocument()
  })

  it('says the run list is loading instead of no runs before /api/runs answers', async () => {
    runsMode = 'pending'
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })

    expect(screen.getByText(tr('experiments.agentPage.runsLoading'))).toBeInTheDocument()
    expect(screen.queryByText(trPattern('experiments.agentPage.noRuns'))).not.toBeInTheDocument()
    expect(
      screen.queryByText(tr('experiments.agentPage.runsAside', { count: 0 })),
    ).not.toBeInTheDocument()
  })

  it('says the run list failed instead of no runs when /api/runs fails', async () => {
    runsMode = 'failed'
    renderPage()

    expect(
      await screen.findByText(tr('experiments.agentPage.runsFailed', { message: 'no runs' })),
    ).toBeInTheDocument()
    expect(screen.queryByText(trPattern('experiments.agentPage.noRuns'))).not.toBeInTheDocument()
  })

  it('does not count the experiments using the agent when GET /api/agents fails', async () => {
    sharedStatus = 403
    renderPage()

    expect(
      await screen.findByText(tr('experiments.agentPage.agentsFailed', { message: 'no access' })),
    ).toBeInTheDocument()
    expect(screen.getByText(tr('experiments.agentPage.usedHereOthersUnknown'))).toBeInTheDocument()
    expect(
      screen.queryByText(tr('experiments.agentPage.usedHereCheckingOthers')),
    ).not.toBeInTheDocument()
    expect(screen.queryByText(/0곳에서 씀/)).not.toBeInTheDocument()
  })

  it('says no runs once the run list arrived empty', async () => {
    renderPage()

    expect(await screen.findByText(tr('experiments.agentPage.noRuns'))).toBeInTheDocument()
    expect(
      screen.getByText(tr('experiments.agentPage.runsAside', { count: 0 })),
    ).toBeInTheDocument()
  })

  it('Edit names the other experiments that will see the change', async () => {
    shared = sharedOf([LINK_HERE, LINK_THERE])
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog')

    expect(
      await within(dialog).findByText(
        trPattern('experiments.agentDialogs.sharedWarning', { count: 1, names: 'router-lab' }),
      ),
    ).toBeInTheDocument()
  })

  it('Edit refuses a name that is not a slug before saving', async () => {
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog')
    const name = within(dialog).getByLabelText('Name')
    await userEvent.clear(name)
    await userEvent.type(name, 'Rsi Coder')

    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
    expect(within(dialog).getByText(tr('experiments.agentDialogs.namePattern'))).toBeInTheDocument()
  })

  it('Edit keeps Save off for a new name while GET /api/agents has failed', async () => {
    sharedStatus = 403
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Name'), '-two')

    expect(
      await within(dialog).findByText(
        tr('experiments.agentDialogs.nameUncheckedFailed', { message: 'no access' }),
      ),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
  })

  it('Edit keeps Save on for an unchanged name while GET /api/agents has failed', async () => {
    sharedStatus = 403
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Description (optional)'), 'note')

    expect(within(dialog).queryByText(/이름이 겹치는지/)).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeEnabled()
  })

  it('Edit opens with the caret in Name and no text selected', async () => {
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const name = within(await screen.findByRole('dialog')).getByLabelText(
      'Name',
    ) as HTMLInputElement

    expect(name).toHaveFocus()
    expect(name.selectionStart).toBe(name.selectionEnd)
  })

  it('Edit keeps the Locked box at its content height inside the scrolling form', async () => {
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const note = await screen.findByText(trPattern('experiments.agentDialogs.lockedNote'))

    // The form grid is min-h-0, so this overflow-hidden cell's row shrinks to 0 and gets squeezed.
    // Rows are bound to content height.
    expect(note.closest('form')).toHaveClass('auto-rows-min')
  })

  it('hides Edit and offers Restore once archived', async () => {
    agent = { ...agent, archived_at: '2026-11-05T00:00:00' }
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })

    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Restore' })).toBeInTheDocument()
  })

  it('restores through POST /api/experiments/{experiment_id}/agents/{id}/restore', async () => {
    agent = { ...agent, archived_at: '2026-11-05T00:00:00' }
    renderPage()
    await screen.findByRole('heading', { name: 'rsi-coder' })
    await userEvent.click(screen.getByRole('button', { name: 'Restore' }))

    expect(await screen.findByRole('button', { name: 'Edit' })).toBeInTheDocument()
    expect(restored).toBe(true)
  })

  it('says the agent goes too when its only link has no runs', async () => {
    const dialog = await openRemove()

    expect(
      await within(dialog).findByText(trPattern('experiments.agentDialogs.removeOrphan')),
    ).toBeInTheDocument()
  })

  it('says only the link goes when another experiment uses the agent', async () => {
    shared = sharedOf([LINK_HERE, LINK_THERE])
    const dialog = await openRemove()

    expect(
      await within(dialog).findByText(
        trPattern('experiments.agentDialogs.removeUnlink', {
          keep: tr('experiments.agentDialogs.removeKeep', { count: 1 }),
        }),
      ),
    ).toBeInTheDocument()
  })

  it('removes a link with no runs without force and returns to the experiment', async () => {
    const dialog = await openRemove()

    expect(within(dialog).getByText(tr('experiments.agentDialogs.removeTitle'))).toBeInTheDocument()
    const remove = within(dialog).getByRole('button', { name: 'Remove' })
    await vi.waitFor(() => expect(remove).toBeEnabled())
    await userEvent.click(remove)

    expect(await screen.findByText('experiment overview')).toBeInTheDocument()
    expect(deleteForce).toBe('false')
  })

  it('archives instead of deleting when runs point at the agent', async () => {
    agent = { ...agent, run_count: 2 }
    const dialog = await openRemove()

    expect(
      within(dialog).getByText(tr('experiments.agentDialogs.archiveTitle')),
    ).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Archive' }))

    await vi.waitFor(() => expect(deleteForce).toBe('false'))
    expect(screen.queryByText('experiment overview')).not.toBeInTheDocument()
  })

  it('asks again before deleting with the runs and sends force', async () => {
    agent = { ...agent, run_count: 2 }
    const dialog = await openRemove()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete with runs' }))

    expect(within(dialog).getByText(tr('experiments.agentDialogs.forceTitle'))).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete 2 runs' }))

    expect(await screen.findByText('experiment overview')).toBeInTheDocument()
    expect(deleteForce).toBe('true')
  })

  it('says why when a forced delete meets an unfinished run', async () => {
    agent = { ...agent, run_count: 2 }
    deleteStatus = 409
    const dialog = await openRemove()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete with runs' }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete 2 runs' }))

    expect(
      await within(dialog).findByText(tr('experiments.messages.unfinishedRuns')),
    ).toBeInTheDocument()
    expect(screen.queryByText('experiment overview')).not.toBeInTheDocument()
  })

  it('keeps Remove disabled when the shared agent list fails to load', async () => {
    sharedStatus = 403
    const dialog = await openRemove()

    expect(
      await within(dialog).findByText(
        tr('experiments.agentPage.agentsFailed', { message: 'no access' }),
      ),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Remove' })).toBeDisabled()
  })
})
