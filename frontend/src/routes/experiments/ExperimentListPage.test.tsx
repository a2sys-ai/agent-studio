import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Experiment } from '@/api/queries/experiments'
import type { RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { ExperimentListPage } from '@/routes/experiments/ExperimentListPage'
import { makeRun } from '@/test/runs'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trPattern } from '@/test/tr'

const EVOLVE: Experiment = {
  id: 'x1',
  name: 'evolve30',
  description: '프롬프트 변경이 성공률을 올리는가',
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

let experiments: Experiment[] | null | 'pending' = [EVOLVE]
let runs: RunSummary[] = []
let posted: unknown = null
let me: unknown = SIGNED_IN_ME

beforeEach(() => {
  me = SIGNED_IN_ME
  experiments = [EVOLVE]
  runs = [
    makeRun({ run_id: 'a', experiment_id: 'x1', model: 'openrouter/upstage/solar-pro4' }),
    makeRun({ run_id: 'b', experiment_id: 'x1', run_by: 'user@example.com', status: 'failed' }),
  ]
  posted = null
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = request.url
      if (url.includes('/api/auth/me')) return json(me)
      if (url.includes('/api/task-sets')) return json([])
      if (url.endsWith('/api/runs')) return json(runs)
      if (url.endsWith('/api/experiments') && request.method === 'POST') {
        posted = await request.json()
        return json({ ...EVOLVE, id: 'x9', name: 'new-one' }, 201)
      }
      if (url.endsWith('/api/experiments')) {
        // 5xx is retried (queryClient's shouldRetry); 4xx shows the failure without retries.
        if (experiments === 'pending') return new Promise<Response>(() => {})
        return experiments ? json(experiments) : json({ code: 'x', message: 'boom' }, 403)
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${url}`)
    }),
  )
})

function renderPage() {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={['/experiments']}>
        <Routes>
          <Route path="/experiments" element={<ExperimentListPage />} />
          <Route path="/experiments/:experimentId" element={<p>opened experiment</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function openNewExperiment() {
  renderPage()
  await screen.findByText('evolve30')
  await userEvent.click(screen.getByRole('button', { name: 'New Experiment' }))
  return screen.findByRole('dialog')
}

describe('ExperimentListPage', () => {
  it('lists an experiment with its owner, models, runs and failures', async () => {
    renderPage()
    const row = (await screen.findByText('evolve30')).closest('tr')!
    expect(row).toHaveTextContent('프롬프트 변경이 성공률을 올리는가')
    expect(row).toHaveTextContent('owner')
    expect(row).not.toHaveTextContent('owner@example.com')
    expect(row).toHaveTextContent('+1')
    expect(row).toHaveTextContent('solar-pro4')
    expect(row).toHaveTextContent('2 repeats')
    expect(row).toHaveTextContent('1 failed')
    expect(screen.getByText('1 of 1')).toBeInTheDocument()
  })

  it('opens the experiment from its row', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('evolve30'))
    expect(await screen.findByText('opened experiment')).toBeInTheDocument()
  })

  it('says the list could not be read', async () => {
    experiments = null
    renderPage()
    expect(await screen.findByText(/불러오지 못했습니다/)).toBeInTheDocument()
  })

  it('does not count 0 of 0 when the list fails', async () => {
    experiments = null
    renderPage()
    expect(await screen.findByText(/불러오지 못했습니다/)).toBeInTheDocument()
    expect(screen.getByText('– of –')).toBeInTheDocument()
    expect(screen.queryByText('0 of 0')).not.toBeInTheDocument()
  })

  it('does not count 0 of 0 before the list arrives', async () => {
    experiments = 'pending'
    renderPage()
    expect(await screen.findByText('– of –')).toBeInTheDocument()
    expect(screen.queryByText('0 of 0')).not.toBeInTheDocument()
  })

  it('shows only the empty card, without table headers, when nothing matches', async () => {
    experiments = []
    renderPage()
    const title = await screen.findByText(tr('experiments.listPage.noExperiments'))
    expect(title.closest('[data-slot="empty"]')).toHaveAttribute('data-size', 'default')
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('invites creating the first experiment when there is none yet (#1869)', async () => {
    experiments = []
    renderPage()
    expect(await screen.findByText(tr('experiments.listPage.noExperiments'))).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'New Experiment' })).toBeInTheDocument()
    expect(screen.queryByText(tr('experiments.listPage.empty'))).not.toBeInTheDocument()
  })

  it('does not invite a viewer to create one when there is no experiment yet (#1869)', async () => {
    experiments = []
    me = { ...SIGNED_IN_ME, role: 'viewer' }
    renderPage()
    expect(
      await screen.findByText(tr('experiments.listPage.noExperimentsViewer')),
    ).toBeInTheDocument()
    expect(
      screen.queryByText(trPattern('experiments.listPage.noExperiments')),
    ).not.toBeInTheDocument()
  })

  it('keeps the filter message when the search hides every experiment (#1869)', async () => {
    renderPage()
    await screen.findByText('evolve30')
    await userEvent.type(
      screen.getByLabelText(tr('experiments.listPage.searchLabel')),
      'nothing-like-this',
    )
    expect(await screen.findByText(tr('experiments.listPage.empty'))).toBeInTheDocument()
    expect(
      screen.queryByText(trPattern('experiments.listPage.noExperimentsViewer')),
    ).not.toBeInTheDocument()
  })

  it('keeps Create off for a name that already exists in another case', async () => {
    const dialog = await openNewExperiment()
    await userEvent.type(within(dialog).getByLabelText('Name'), 'EVOLVE30')

    expect(within(dialog).getByText(tr('experiments.messages.duplicateName'))).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeDisabled()
  })

  it('creates the experiment and opens it', async () => {
    const dialog = await openNewExperiment()
    await userEvent.type(within(dialog).getByLabelText('Name'), 'new-one')
    await userEvent.type(within(dialog).getByLabelText('Description'), '무엇을 보나')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    expect(await screen.findByText('opened experiment')).toBeInTheDocument()
    expect(posted).toEqual({
      name: 'new-one',
      description: '무엇을 보나',
      notify: true,
    })
  })

  it('asks before closing with typed values', async () => {
    const dialog = await openNewExperiment()
    await userEvent.type(within(dialog).getByLabelText('Name'), 'half')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))

    expect(
      within(dialog).getByText(tr('experiments.discardFooter.unsavedWarning')),
    ).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Discard' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})
