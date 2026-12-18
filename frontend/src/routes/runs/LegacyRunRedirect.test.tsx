import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { RunSummary } from '@/api/queries/runs'
import { createQueryClient } from '@/app/queryClient'
import { LegacyProblemRedirect, LegacyRunRedirect } from '@/routes/runs/LegacyRunRedirect'
import { makeRun } from '@/test/runs'
import { SIGNED_IN_ME } from '@/test/setup'

const REPEAT = makeRun({ run_id: 'r', id: 'run-1', experiment_id: 'x1', variant_id: 'v1' })
const FORK = makeRun({
  run_id: 'f',
  id: 'fork-1',
  kind: 'fork',
  experiment_id: 'x1',
  variant_id: 'v1',
})

let runs: RunSummary[] = []

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function Where() {
  const location = useLocation()
  return <p>at {location.pathname}</p>
}

function renderAt(path: string) {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/runs/:runId" element={<LegacyRunRedirect />} />
          <Route path="/runs/:runId/problems/:instanceId" element={<LegacyProblemRedirect />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  runs = [REPEAT, FORK]
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input instanceof Request ? input.url : String(input), 'http://localhost')
      if (url.pathname === '/api/auth/me') return json(SIGNED_IN_ME)
      const run = runs.find((item) => url.pathname === `/api/runs/${item.id}`)
      return run ? json(run) : json({ message: 'Run not found.' }, 404)
    }),
  )
})

describe('옛 실행 주소', () => {
  it('/runs/{id} 는 그 실행의 반복 화면을 연다', async () => {
    renderAt('/runs/run-1')
    expect(await screen.findByText('at /experiments/x1/runs/v1/repeats/run-1')).toBeInTheDocument()
  })

  it('/runs/{id}/problems/{task} 는 그 문제 화면을 연다', async () => {
    renderAt(`/runs/run-1/problems/${encodeURIComponent('terminal-bench/fix-git')}`)
    expect(
      await screen.findByText(
        'at /experiments/x1/runs/v1/repeats/run-1/problems/terminal-bench%2Ffix-git',
      ),
    ).toBeInTheDocument()
  })

  it('단독 Trace 화면이 보내는 ?tab=trace 는 문제의 Trace 탭으로 간다', async () => {
    renderAt('/runs/run-1/problems/fix-git?tab=trace')
    expect(
      await screen.findByText('at /experiments/x1/runs/v1/repeats/run-1/problems/fix-git/trace'),
    ).toBeInTheDocument()
  })

  it('fork 실행은 Fork 화면을 연다', async () => {
    renderAt('/runs/fork-1')
    expect(await screen.findByText('at /experiments/x1/forks/fork-1')).toBeInTheDocument()
  })

  it('없는 실행이면 그렇다고 알린다', async () => {
    renderAt('/runs/nope')
    expect(await screen.findByText('Run not found')).toBeInTheDocument()
  })
})
