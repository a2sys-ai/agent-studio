import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Experiment } from '@/api/queries/experiments'
import { createQueryClient } from '@/app/queryClient'
import { ExperimentFormDialog } from '@/routes/experiments/ExperimentFormDialog'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr } from '@/test/tr'

const EVOLVE: Experiment = {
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

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

// 'pending' 이면 목록 요청에 답하지 않는다. 조회가 끝나기 전의 창을 본다.
let list: 'pending' | 'failed' | Experiment[] = [EVOLVE]
let posts = 0
let patches = 0

beforeEach(() => {
  list = [EVOLVE]
  posts = 0
  patches = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const path = new URL(request.url).pathname
      if (path === '/api/auth/me') return json(SIGNED_IN_ME)
      if (path === '/api/me/notifications') return json(null)
      if (path === '/api/experiments' && request.method === 'POST') {
        posts += 1
        return json({ ...EVOLVE, id: 'x9', name: 'fresh' }, 201)
      }
      if (path === '/api/experiments/x1' && request.method === 'PATCH') {
        patches += 1
        return json(EVOLVE)
      }
      if (path === '/api/experiments') {
        if (list === 'pending') return new Promise<Response>(() => {})
        // 5xx 는 다시 묻는다(queryClient 의 shouldRetry). 재시도 없이 실패를 보려고 4xx 로 둔다.
        if (list === 'failed') return json({ code: 'forbidden', message: 'no list' }, 403)
        return json(list)
      }
      throw new Error(`stub 되지 않은 요청: ${request.method} ${path}`)
    }),
  )
})

function renderNew() {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <ExperimentFormDialog mode="new" onClose={() => {}} onCreated={() => {}} />
    </QueryClientProvider>,
  )
  return screen.findByRole('dialog')
}

describe('ExperimentFormDialog name check', () => {
  it('does not POST /api/experiments when submitted before the Experiment list arrives', async () => {
    list = 'pending'
    const dialog = await renderNew()
    await userEvent.type(within(dialog).getByLabelText('Name'), 'fresh{Enter}')

    expect(
      within(dialog).getByText(tr('experiments.formDialog.uncheckedLoading')),
    ).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeDisabled()
    expect(posts).toBe(0)
  })

  it('does not POST /api/experiments when the Experiment list failed', async () => {
    list = 'failed'
    const dialog = await renderNew()
    await userEvent.type(within(dialog).getByLabelText('Name'), 'fresh')

    expect(
      await within(dialog).findByText(
        tr('experiments.formDialog.uncheckedFailed', { message: 'no list' }),
      ),
    ).toBeInTheDocument()
    await userEvent.type(within(dialog).getByLabelText('Name'), '{Enter}')
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeDisabled()
    expect(posts).toBe(0)
  })

  it('creates once the list arrived without the name', async () => {
    const dialog = await renderNew()
    await waitFor(() => expect(screen.queryByText(/이름이 겹치는지/)).not.toBeInTheDocument())
    await userEvent.type(within(dialog).getByLabelText('Name'), 'fresh')
    await waitFor(() =>
      expect(within(dialog).getByRole('button', { name: 'Create' })).toBeEnabled(),
    )
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create' }))

    await waitFor(() => expect(posts).toBe(1))
  })

  it('does not PATCH a renamed experiment from Settings before the list arrives', async () => {
    list = 'pending'
    render(
      <QueryClientProvider client={createQueryClient()}>
        <ExperimentFormDialog mode="settings" experiment={EVOLVE} onClose={() => {}} />
      </QueryClientProvider>,
    )
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Name'), '-b')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    expect(within(dialog).getByText(/목록을 불러오는 중이라/)).toBeInTheDocument()
    expect(patches).toBe(0)
  })

  it('saves an unchanged name from Settings before the list arrives', async () => {
    list = 'pending'
    render(
      <QueryClientProvider client={createQueryClient()}>
        <ExperimentFormDialog mode="settings" experiment={EVOLVE} onClose={() => {}} />
      </QueryClientProvider>,
    )
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Description'), 'why')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(patches).toBe(1))
  })
})
