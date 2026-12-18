import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { RUNS_KEY, type RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { ExperimentPage } from '@/routes/experiments/ExperimentPage'
import { EXPERIMENT_RUNS_POLL_MS } from '@/routes/experiments/useRunsPolling'
import { makeRun } from '@/test/runs'
import { SIGNED_IN_ME } from '@/test/setup'

const EXPERIMENT = {
  id: 'x1',
  name: 'evolve30',
  description: '',
  owner: 'owner@example.com',
  owner_email: 'owner@example.com',
  visibility: 'public',
  editors: [],
  viewers: [],
  can: ['view', 'run', 'edit', 'delete_run', 'delete', 'manage_access', 'transfer'],
  notify: false,
  slack_channel: null,
  created_at: '2026-11-01T00:00:00',
  updated_at: '2026-11-01T00:00:00',
  agent_count: 1,
}

const AGENT = {
  id: 'a1',
  experiment_id: 'x1',
  name: 'rsi-coder',
  runtime: 'mini-swe-agent',
  repo: '',
  branch: '',
  entry_file: '',
  description: '',
  labels: [],
  creator: 'owner@example.com',
  created_at: '2026-11-01T00:00:00',
  archived_at: null,
  run_count: 1,
}

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
}

function failure() {
  return new Response(JSON.stringify({ code: 'internal', message: 'boom', request_id: 'r' }), {
    status: 500,
    headers: { 'content-type': 'application/json' },
  })
}

function run(run_id: string, status: RunSummary['status'], done = 0) {
  return makeRun({ run_id, experiment_id: 'x1', agent_id: 'a1', status, done })
}

/** What the server holds. The list returns all of it, the poll only its unfinished runs. */
let runs: RunSummary[] = []
let listCalls = 0
let listFails = false
/** While set, the run list answer waits for it. */
let listHold: Promise<void> | null = null
let pollCalls: string[] = []
let view: ReturnType<typeof render>
/** Set to make the next polls fail or answer with something other than `runs`. */
let pollAnswer: (() => Response) | null = null

beforeEach(() => {
  listCalls = 0
  listFails = false
  listHold = null
  pollCalls = []
  pollAnswer = null
  // Only the poll interval is faked; responses and waits run on real time.
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input instanceof Request ? input.url : String(input))
      const path = url.pathname
      if (path === '/api/auth/me') return json(SIGNED_IN_ME)
      if (path === '/api/experiments/x1') return json(EXPERIMENT)
      if (path === '/api/experiments/x1/agents') return json([AGENT])
      if (path === '/api/runs/unfinished') {
        pollCalls.push(url.search)
        if (pollAnswer) return pollAnswer()
        return json(runs.filter((r) => r.status === 'queued' || r.status === 'running'))
      }
      if (path === '/api/runs') {
        listCalls += 1
        const answer = runs
        await listHold
        if (listFails) return failure()
        return json(answer)
      }
      // A running row asks for progress; this run has published none yet.
      if (path.endsWith('/progress')) return new Response(null, { status: 404 })
      return json([])
    }),
  )
})

afterEach(() => vi.useRealTimers())

/** Status shown in the Runs table. The page header has a pill of its own for the experiment. */
function statusPills() {
  return [...document.querySelectorAll('tr [data-slot="status-pill"]')].map((el) => el.textContent)
}

async function renderOverview() {
  const client = createQueryClient()
  view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/experiments/x1']}>
        <Routes>
          <Route path="/experiments/:experimentId" element={<ExperimentPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await screen.findByRole('heading', { name: 'evolve30' })
  return client
}

function cachedRun(client: ReturnType<typeof createQueryClient>, runId: string) {
  return client.getQueryData<RunSummary[]>(RUNS_KEY)?.find((r) => r.run_id === runId)
}

describe('ExperimentPage run status polling', () => {
  it('shows a queued run as running by rereading only the unfinished runs', async () => {
    runs = [run('a', 'queued')]
    await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('queued'))
    const listed = listCalls

    runs = [run('a', 'running')]
    vi.advanceTimersByTime(EXPERIMENT_RUNS_POLL_MS)

    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    expect(statusPills()).not.toContain('queued')
    expect(pollCalls).toEqual(['?experiment_id=x1'])
    expect(listCalls).toBe(listed)
  })

  it('replaces only the unfinished row and leaves a finished run as it was', async () => {
    runs = [run('a', 'running', 1), run('b', 'completed', 10)]
    const client = await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    const finished = cachedRun(client, 'b')

    runs = [run('a', 'running', 5), run('b', 'completed', 10)]
    vi.advanceTimersByTime(EXPERIMENT_RUNS_POLL_MS)

    await vi.waitFor(() => expect(cachedRun(client, 'a')?.done).toBe(5))
    expect(cachedRun(client, 'b')).toBe(finished)
  })

  it('rereads the run list once when a run finishes, then stops', async () => {
    runs = [run('a', 'running')]
    await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    const listed = listCalls

    runs = [run('a', 'completed', 10)]
    vi.advanceTimersByTime(EXPERIMENT_RUNS_POLL_MS)
    await vi.waitFor(() => expect(statusPills()).toContain('completed'))
    await vi.advanceTimersByTimeAsync(EXPERIMENT_RUNS_POLL_MS * 3)

    expect(listCalls).toBe(listed + 1)
    expect(pollCalls).toHaveLength(1)
  })

  it('does not poll when every run has already finished', async () => {
    runs = [run('a', 'completed')]
    await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('completed'))
    const listed = listCalls

    await vi.advanceTimersByTimeAsync(EXPERIMENT_RUNS_POLL_MS * 3)

    expect(pollCalls).toEqual([])
    expect(listCalls).toBe(listed)
  })

  it('keeps a finished status when a poll answer from before it arrives late', async () => {
    runs = [run('a', 'running')]
    const client = await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    pollAnswer = () => {
      // The run was stopped while this answer was on its way.
      client.setQueryData<RunSummary[]>(RUNS_KEY, [run('a', 'stopped')])
      return json([run('a', 'running')])
    }

    await vi.advanceTimersByTimeAsync(EXPERIMENT_RUNS_POLL_MS)

    await vi.waitFor(() => expect(pollCalls).toHaveLength(1))
    await vi.waitFor(() => expect(statusPills()).toContain('stopped'))
    expect(cachedRun(client, 'a')?.status).toBe('stopped')
  })

  it('leaves the time the run list was last read in full unchanged', async () => {
    runs = [run('a', 'running', 1)]
    const client = await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    const readAt = client.getQueryState(RUNS_KEY)?.dataUpdatedAt

    runs = [run('a', 'running', 5)]
    vi.advanceTimersByTime(EXPERIMENT_RUNS_POLL_MS)

    await vi.waitFor(() => expect(cachedRun(client, 'a')?.done).toBe(5))
    expect(client.getQueryState(RUNS_KEY)?.dataUpdatedAt).toBe(readAt)
  })

  it('rereads the run list when the poll fails', async () => {
    runs = [run('a', 'running')]
    await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    const listed = listCalls
    pollAnswer = failure

    runs = [run('a', 'completed', 10)]
    vi.advanceTimersByTime(EXPERIMENT_RUNS_POLL_MS)

    await vi.waitFor(() => expect(statusPills()).toContain('completed'))
    expect(listCalls).toBe(listed + 1)
  })

  it('rereads a failed run list instead of writing rows over its error', async () => {
    runs = [run('a', 'running')]
    const client = await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    listFails = true
    await client.refetchQueries({ queryKey: RUNS_KEY, exact: true })
    expect(client.getQueryState(RUNS_KEY)?.error).toBeTruthy()
    const listed = listCalls
    listFails = false

    runs = [run('a', 'running'), run('b', 'completed', 10)]
    vi.advanceTimersByTime(EXPERIMENT_RUNS_POLL_MS)

    await vi.waitFor(() => expect(cachedRun(client, 'b')?.status).toBe('completed'))
    expect(listCalls).toBeGreaterThan(listed)
  })

  it('leaves a list read under way to finish when a poll asks for another', async () => {
    runs = [run('a', 'running')]
    const client = await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    const listed = listCalls
    let release = () => {}
    listHold = new Promise((resolve) => (release = resolve))
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    pollAnswer = () => {
      // The run was stopped and the list is being read again when this answer comes.
      void client.invalidateQueries({ queryKey: RUNS_KEY, exact: true })
      return json([run('a', 'running')])
    }

    runs = [run('a', 'stopped')]
    vi.advanceTimersByTime(EXPERIMENT_RUNS_POLL_MS)
    // The list answer is held until the poll has asked for the list as well.
    await vi.waitFor(() => expect(invalidate).toHaveBeenCalledTimes(2))
    release()

    await vi.waitFor(() => expect(statusPills()).toContain('stopped'))
    expect(listCalls).toBe(listed + 1)
  })

  it.each([
    ['failed', () => failure()],
    ['successful', () => json([run('a', 'running', 5)])],
  ])('drops a %s poll answer that arrives after the screen is left', async (_, answer) => {
    runs = [run('a', 'running', 1)]
    const client = await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    pollAnswer = () => {
      view.unmount()
      return answer()
    }

    await vi.advanceTimersByTimeAsync(EXPERIMENT_RUNS_POLL_MS)
    await vi.waitFor(() => expect(pollCalls).toHaveLength(1))
    await new Promise((resolve) => setTimeout(resolve, 20))

    expect(client.getQueryState(RUNS_KEY)?.isInvalidated).toBe(false)
    expect(cachedRun(client, 'a')?.done).toBe(1)
  })

  it('skips the poll while the tab is hidden', async () => {
    runs = [run('a', 'running')]
    await renderOverview()
    await vi.waitFor(() => expect(statusPills()).toContain('running'))
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)

    await vi.advanceTimersByTimeAsync(EXPERIMENT_RUNS_POLL_MS)

    expect(pollCalls).toEqual([])
    hidden.mockRestore()
  })
})
