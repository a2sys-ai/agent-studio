import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { TaskSet } from '@/api/queries/taskSets'
import i18n from '@/i18n'
import en from '@/locales/en/datasets.json'
import ko from '@/locales/ko/datasets.json'
import { TaskSetDialog } from '@/routes/datasets/TaskSetDialog'
import { createTestQueryClient } from '@/test/queryClient'
import { tr } from '@/test/tr'

const DRAFT = {
  id: 'bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb',
  name: 'agent-hackathon-medium',
  description: '',
  dataset: 'terminal-bench',
  dataset_version: '2.0',
  task_count: 1,
  locked: false,
  archived: false,
  published: true,
  run_count: 0,
  experiments: [],
  creator: 'User',
  created_at: '2026-08-06T00:00:00',
  takes_verifier_model: false,
  takes_reward_check: false,
  task_names: ['regex-log'],
} as unknown as TaskSet

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

/** The edit of DRAFT fails with this status and code. */
function stubRefusedSave(status: number, code: string, message: string) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      const path = decodeURIComponent(new URL(request.url).pathname)
      if (path === '/api/datasets/terminal-bench/2.0/tasks') return json([])
      if (path === `/api/task-sets/${DRAFT.id}` && request.method === 'PATCH')
        return json({ code, message, request_id: 'r' }, status)
      throw new Error(`unstubbed request: ${request.method} ${path}`)
    }),
  )
}

async function save() {
  const user = userEvent.setup()
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <TaskSetDialog
        mode="edit"
        taskSet={DRAFT}
        datasetTitle="Terminal-Bench 2.0"
        onClose={() => {}}
        onSaved={() => {}}
      />
    </QueryClientProvider>,
  )
  const dialog = await screen.findByRole('dialog', { name: 'Edit taskset' })
  await user.click(within(dialog).getByRole('button', { name: 'Save' }))
  return dialog
}

describe('Edit taskset failures', () => {
  it('says the taskset is locked, not that the name is taken, on a lock conflict', async () => {
    stubRefusedSave(
      409,
      'task_set_locked',
      "A locked task set's name and tasks cannot be changed. Duplicate it instead.",
    )
    const dialog = await save()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(ko.messages.taskSetLocked)
    expect(dialog).not.toHaveTextContent(ko.messages.nameTaken)
  })

  it('still says the name is taken on a name conflict', async () => {
    stubRefusedSave(409, 'task_set_name_taken', 'A task set with the same name already exists.')
    const dialog = await save()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(ko.messages.nameTaken)
    expect(within(dialog).getAllByRole('alert')).toHaveLength(1)
  })

  it('says the taskset is archived, not that the name is taken, on an archive conflict', async () => {
    stubRefusedSave(
      409,
      'task_set_archived',
      'An archived taskset cannot be published. Unarchive it, then publish.',
    )
    const dialog = await save()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      tr('common.apiError.taskSetArchived'),
    )
    expect(dialog).not.toHaveTextContent(ko.messages.nameTaken)
  })

  it('asks to sign in again when the session has expired', async () => {
    stubRefusedSave(401, 'unauthorized', 'Sign-in required.')
    const dialog = await save()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(ko.messages.sessionExpired)
  })

  it('says the taskset was deleted when it is gone', async () => {
    stubRefusedSave(404, 'not_found', 'Task set not found.')
    const dialog = await save()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(ko.messages.taskSetMissing)
  })

  it.each([
    ['taskSetLocked', 409, 'task_set_locked'],
    ['sessionExpired', 401, 'unauthorized'],
    ['taskSetMissing', 404, 'not_found'],
  ] as const)('shows %s in English on the EN screen', async (key, status, code) => {
    await i18n.changeLanguage('en')
    stubRefusedSave(status, code, 'English server text')
    const dialog = await save()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(en.messages[key])
  })
})
