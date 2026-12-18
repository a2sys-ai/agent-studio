import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { InboxRead } from '@/api/queries/inbox'
import { createQueryClient } from '@/app/queryClient'
import { NotificationsMenu } from '@/layouts/NotificationsMenu'
import { tr } from '@/test/tr'

const STUCK = {
  id: 'i1',
  status: 'stuck',
  title: 'router-lab',
  body: 'slimwise-p50 실행이 멈췄습니다.',
  link: '/experiments/e1/runs/v1/repeats/r1',
  created_at: '2026-11-13T06:00:00',
} as const

function json(body: unknown, status = 200) {
  return new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function stubApi(initial: InboxRead) {
  let current = initial
  const fetch = vi.fn(async (input: RequestInfo | URL) => {
    const request = input instanceof Request ? input : new Request(input)
    const { pathname } = new URL(request.url)
    if (pathname === '/api/me/inbox' && request.method === 'GET') return json(current)
    if (pathname === '/api/me/inbox/seen' && request.method === 'POST') {
      current = { ...current, unread: 0 }
      return new Response(null, { status: 204 })
    }
    throw new Error(`stub 되지 않은 요청: ${request.method} ${pathname}`)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>
}

function renderMenu() {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <Routes>
          <Route
            path="*"
            element={
              <>
                <NotificationsMenu />
                <Where />
                <button type="button">outside</button>
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('NotificationsMenu', () => {
  it('shows unread badge on the bell', async () => {
    stubApi({ items: [STUCK], unread: 1 })
    renderMenu()
    expect(await screen.findByLabelText('Notifications, 1 unread')).toBeInTheDocument()
    expect(screen.getByText('1')).toBeInTheDocument()
  })

  it('marks seen on open and lists the item', async () => {
    const user = userEvent.setup()
    const fetch = stubApi({ items: [STUCK], unread: 1 })
    renderMenu()
    await user.click(await screen.findByLabelText('Notifications, 1 unread'))

    expect(await screen.findByText('router-lab')).toBeInTheDocument()
    expect(screen.getByText('slimwise-p50 실행이 멈췄습니다.')).toBeInTheDocument()
    expect(screen.getByText('Stuck')).toHaveAttribute('data-tone', 'warn')
    await waitFor(() => expect(screen.getByLabelText('Notifications')).toBeInTheDocument())
    const posted = fetch.mock.calls.some(
      ([input]) => input instanceof Request && input.method === 'POST',
    )
    expect(posted).toBe(true)
  })

  it('shows empty text without items', async () => {
    const user = userEvent.setup()
    stubApi({ items: [], unread: 0 })
    renderMenu()
    await user.click(await screen.findByLabelText('Notifications'))
    expect(await screen.findByText(tr('common.notifications.empty'))).toBeInTheDocument()
  })

  it('navigates to the link and closes on item click', async () => {
    const user = userEvent.setup()
    stubApi({ items: [STUCK], unread: 0 })
    renderMenu()
    await user.click(await screen.findByLabelText('Notifications'))
    await user.click(await screen.findByText('router-lab'))
    expect(screen.getByTestId('where')).toHaveTextContent(STUCK.link)
    await waitFor(() => expect(screen.queryByText('slimwise-p50 실행이 멈췄습니다.')).toBeNull())
  })

  it('test_status_tones', async () => {
    const user = userEvent.setup()
    const expected = {
      completed: ['Completed', 'good'],
      succeeded: ['Succeeded', 'good'],
      failed: ['Failed', 'crit'],
      stopped: ['Stopped', 'muted'],
      stuck: ['Stuck', 'warn'],
      waiting: ['Waiting', 'warn'],
    } as const
    const items = Object.keys(expected).map((status, i) => ({
      ...STUCK,
      id: `i${i}`,
      status: status as keyof typeof expected,
    }))
    stubApi({ items, unread: 0 })
    renderMenu()
    await user.click(await screen.findByLabelText('Notifications'))
    for (const [label, tone] of Object.values(expected)) {
      expect(await screen.findByText(label)).toHaveAttribute('data-tone', tone)
    }
  })

  it('test_outside_click_closes_only', async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    stubApi({ items: [STUCK], unread: 0 })
    renderMenu()
    await user.click(await screen.findByLabelText('Notifications'))
    expect(await screen.findByText('router-lab')).toBeInTheDocument()
    // When modal, the outside receives no clicks while open.
    expect(document.body.style.pointerEvents).toBe('none')
    await user.click(screen.getByText('outside', { selector: 'button' }))
    await waitFor(() => expect(screen.queryByText('router-lab')).toBeNull())
    expect(document.body.style.pointerEvents).not.toBe('none')
  })
})
