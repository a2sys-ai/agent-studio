import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { TaskSetSummary } from '@/api/queries/taskSets'
import ko from '@/locales/ko/datasets.json'
import { DeleteTaskSetDialog } from '@/routes/datasets/DeleteTaskSetDialog'
import { createTestQueryClient } from '@/test/queryClient'

const GONE = {
  id: 'bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb',
  name: 'agent-hackathon-medium',
  run_count: 0,
} as TaskSetSummary

describe('Delete taskset', () => {
  it('says the taskset was already deleted on 404', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const request = input instanceof Request ? input : new Request(input)
        const path = new URL(request.url).pathname
        if (path === `/api/task-sets/${GONE.id}` && request.method === 'DELETE')
          return new Response(
            JSON.stringify({ code: 'not_found', message: 'Task set not found.', request_id: 'r' }),
            { status: 404, headers: { 'content-type': 'application/json' } },
          )
        throw new Error(`unstubbed request: ${request.method} ${path}`)
      }),
    )
    const user = userEvent.setup()
    render(
      <QueryClientProvider client={createTestQueryClient()}>
        <DeleteTaskSetDialog taskSet={GONE} onClose={() => {}} onDeleted={() => {}} />
      </QueryClientProvider>,
    )
    const dialog = await screen.findByRole('dialog', { name: 'Delete taskset' })

    await user.click(within(dialog).getByRole('button', { name: 'Delete' }))

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(ko.messages.taskSetMissing)
  })
})
