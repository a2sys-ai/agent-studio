import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import type { TaskSetSummary } from '@/api/queries/taskSets'
import ko from '@/locales/ko/datasets.json'
import { useTaskSetActions } from '@/routes/datasets/useTaskSetActions'
import { createTestQueryClient } from '@/test/queryClient'

const GONE = { id: 'bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb' } as TaskSetSummary

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const NOT_FOUND = { code: 'not_found', message: 'Task set not found.', request_id: 'r' }

/** Every request for GONE answers 404, as it does once another session deleted it. */
function stubGone() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      const path = new URL(request.url).pathname
      if (path === `/api/task-sets/${GONE.id}`) return json(NOT_FOUND, 404)
      throw new Error(`unstubbed request: ${request.method} ${path}`)
    }),
  )
}

function renderActions() {
  stubGone()
  const onFlash = vi.fn()
  const client = createTestQueryClient()
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const { result } = renderHook(
    () => useTaskSetActions({ allSets: [], onFlash, onDuplicated: () => {} }),
    { wrapper },
  )
  return { actions: () => result.current, onFlash }
}

describe('useTaskSetActions on a deleted taskset', () => {
  it('says the taskset was deleted when Edit cannot load it', async () => {
    const { actions, onFlash } = renderActions()

    await act(() => actions().edit(GONE))

    expect(onFlash).toHaveBeenCalledWith(ko.messages.taskSetMissing)
  })

  it('says the taskset was deleted when Duplicate cannot load it', async () => {
    const { actions, onFlash } = renderActions()

    await act(() => actions().duplicate(GONE))

    expect(onFlash).toHaveBeenCalledWith(ko.messages.taskSetMissing)
  })

  it.each(['publish', 'archive'] as const)(
    'says the taskset was deleted when %s is refused with 404',
    async (action) => {
      const { actions, onFlash } = renderActions()

      act(() => actions()[action](GONE, true))

      await waitFor(() => expect(onFlash).toHaveBeenCalledWith(ko.messages.taskSetMissing))
    },
  )
})
