import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import type { Rollout } from '@/api/queries/rollouts'
import { createQueryClient } from '@/app/queryClient'
import { ForkLineage } from '@/routes/fork/ForkLineage'
import { kindLabelOf } from '@/routes/fork/format'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr, trText } from '@/test/tr'

function rollout(overrides: Partial<Rollout> & { id: string }): Rollout {
  return {
    forked_from: null,
    harness: 'mini-swe-agent',
    model: 'litellm/example/glm-5.3-flash',
    status: 'completed',
    edit_kind: null,
    spec: null,
    replay: null,
    failure: null,
    template_differences: null,
    reward: null,
    labels: {},
    created_by: 'me@example.com',
    created_at: '2026-10-09T00:00:00',
    finished_at: null,
    ...overrides,
  }
}

function stub(rollouts: Rollout[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      const body = url.includes('/api/auth/me')
        ? SIGNED_IN_ME
        : rollouts.find((one) => url.endsWith(`/api/rollouts/${one.id}`))
      if (!body) throw new Error(`stub 되지 않은 요청: ${url}`)
      return new Response(JSON.stringify(body), {
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
}

function renderLineage(id: string) {
  const { container } = render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <ForkLineage rolloutId={id} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return container
}

/** The lineage line, found through its original-trial link since the line opens with that link. */
async function lineageLine() {
  return (await screen.findByRole('link', { name: '원래 trial' })).closest('p')!
}

const PARENT = rollout({
  id: 'parent',
  labels: { 'studio.run': 'run-0', 'studio.task': 'tb/fix-git' },
})

describe('ForkLineage', () => {
  it('원래 trial 과 지점, 바꾸기, replay 결과, 멈춘 이유를 한 줄에 적는다', async () => {
    stub([
      PARENT,
      rollout({
        id: 'fork',
        forked_from: { rollout_id: 'parent', part: 1, step_id: 4 },
        edit_kind: 'append_user_message',
        status: 'failed',
        replay: { status: 'failed', mismatch_count: 2, mismatches: [] },
        failure: { kind: 'replay', message: '스텝 3 에서 어긋남' },
      }),
    ])
    renderLineage('fork')

    expect(await screen.findByRole('link', { name: '원래 trial' })).toHaveAttribute(
      'href',
      '/runs/run-0/problems/tb%2Ffix-git',
    )
    const line = await lineageLine()
    expect(line).toHaveTextContent(
      trText('fork.lineage.fromTrial', {
        step: 4,
        part: tr('fork.lineage.part', { part: 1 }),
        kind: kindLabelOf('append_user_message'),
        model: 'litellm/example/glm-5.3-flash',
      }),
    )
    expect(line).toHaveTextContent(trText('fork.lineage.replayDiverged', { count: 2 }))
    expect(line).toHaveTextContent(
      `${trText('fork.lineage.stopped', { kind: 'replay' })}스텝 3 에서 어긋남`,
    )
  })

  it('멈춘 이유에 < > 가 있어도 서버가 준 문장을 그대로 보인다', async () => {
    const message = 'expected <path> but got <b>none</b> & a < b'
    stub([
      PARENT,
      rollout({
        id: 'fork',
        forked_from: { rollout_id: 'parent', part: 1, step_id: 4 },
        status: 'failed',
        failure: { kind: 'tool', message },
      }),
    ])
    renderLineage('fork')

    expect(await lineageLine()).toHaveTextContent(
      `${trText('fork.lineage.stopped', { kind: 'tool' })}${message}`,
    )
    // Its own element, not text interpolated into the translation, so Trans never parses it.
    expect(screen.getByText(message, { normalizer: (text) => text })).toBeInTheDocument()
  })

  it('replay 가 일치했으면 matched 로 적는다', async () => {
    stub([
      PARENT,
      rollout({
        id: 'fork',
        forked_from: { rollout_id: 'parent', part: 1, step_id: 4 },
        replay: { status: 'matched', mismatch_count: 0, mismatches: [] },
      }),
    ])
    renderLineage('fork')

    expect(await lineageLine()).toHaveTextContent('replay matched')
  })

  it('replay 를 확인하지 않았으면 replay 문구를 적지 않는다', async () => {
    stub([
      PARENT,
      rollout({
        id: 'fork',
        forked_from: { rollout_id: 'parent', part: 1, step_id: 4 },
        replay: { status: 'unchecked', mismatch_count: 0, mismatches: [] },
      }),
    ])
    renderLineage('fork')

    expect(await lineageLine()).not.toHaveTextContent('replay')
  })

  it('rollout 조회가 실패하면 사라지지 않고 이유를 보인다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = input instanceof Request ? input.url : String(input)
        const [body, status] = url.includes('/api/auth/me')
          ? [SIGNED_IN_ME, 200]
          : [{ code: 'forbidden', message: '권한이 없습니다', request_id: 'x' }, 403]
        return new Response(JSON.stringify(body), {
          status,
          headers: { 'content-type': 'application/json' },
        })
      }),
    )
    renderLineage('fork')

    expect(await screen.findByText(/Fork 계보를 불러오지 못했습니다/)).toHaveTextContent(
      '권한이 없습니다',
    )
  })

  it('fork 하지 않은 rollout 이면 아무것도 그리지 않는다', async () => {
    stub([PARENT])
    const container = renderLineage('parent')

    // It must stay empty even after reading that rollout.
    const asked = () =>
      vi
        .mocked(fetch)
        .mock.calls.some(([input]) =>
          (input instanceof Request ? input.url : String(input)).endsWith('/api/rollouts/parent'),
        )
    await vi.waitFor(() => expect(asked()).toBe(true))
    expect(container).toBeEmptyDOMElement()
  })
})
