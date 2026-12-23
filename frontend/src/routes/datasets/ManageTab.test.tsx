import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { Dataset } from '@/api/queries/catalog'
import i18n from '@/i18n'
import en from '@/locales/en/datasets.json'
import ko from '@/locales/ko/datasets.json'
import { ManageTab } from '@/routes/datasets/ManageTab'
import { createTestQueryClient } from '@/test/queryClient'

const HUB = {
  name: 'terminal-bench/terminal-bench-2-1',
  version: 'sha256:aaaa',
  task_count: 3,
  source: 'hub',
  runnable: true,
  unrunnable_reason: null,
  unrunnable_code: null,
  unrunnable_task_count: 0,
  latest_version: 'sha256:bbbb',
  registry_description: '',
  title: 'Terminal-Bench 2.1',
  description: '',
  recommended_use: '',
  note: '',
  published: true,
  published_by: 'admin@example.com',
  published_at: '2026-09-10T00:00:00',
  takes_verifier_model: false,
  scoring: { metric: 'accuracy', unit: '%', reward_min: 0, reward_max: 1 },
  scoring_method: null,
} as unknown as Dataset

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const REFUSED = { code: 'validation_failed', message: 'not pinnable', request_id: 'r' }

/** The server answers every pin with `answer`, which may be a promise the test resolves later. */
function stubPin(answer: () => Response | Promise<Response>) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      const path = decodeURIComponent(new URL(request.url).pathname)
      if (path === '/api/users/account-names') return json([])
      if (path === `/api/datasets/${HUB.name}/pinned-version` && request.method === 'PUT')
        return answer()
      if (path === '/api/datasets') return json([])
      throw new Error(`unstubbed request: ${request.method} ${path}`)
    }),
  )
}

const stubRefusedPin = () => stubPin(() => json(REFUSED, 422))

/** Holds the pin until the test calls the returned function with the response. */
function stubHeldPin() {
  let release: (response: Response) => void = () => {}
  stubPin(() => new Promise<Response>((resolve) => (release = resolve)))
  return (response: Response) => release(response)
}

async function pin(version: string, onVersion: (version: string) => void = () => {}) {
  const user = userEvent.setup()
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <ManageTab
        dataset={HUB}
        tasks={[]}
        sets={[]}
        experiments={0}
        runs={0}
        onFlash={() => {}}
        onVersion={onVersion}
      />
    </QueryClientProvider>,
  )
  await user.click(screen.getByRole('button', { name: 'Select version' }))
  const dialog = await screen.findByRole('dialog', { name: 'Select version' })
  const input = within(dialog).getByLabelText('Version')
  await user.clear(input)
  await user.type(input, version)
  await user.click(within(dialog).getByRole('button', { name: 'Save' }))
  return { user, dialog, input }
}

describe('Select version', () => {
  it('says a Hub dataset pins only to a digest when a tag is refused', async () => {
    stubRefusedPin()
    const { dialog } = await pin('latest')

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      ko.messages.versionDigestOnly,
    )
  })

  it('says the digest rule in English on the EN screen', async () => {
    await i18n.changeLanguage('en')
    stubRefusedPin()
    const { dialog } = await pin('latest')

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      en.messages.versionDigestOnly,
    )
  })

  it('does not blame the tag when a digest is refused', async () => {
    stubRefusedPin()
    const { dialog } = await pin('sha256:cccc')

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(ko.messages.pinVersionFailed)
  })

  it('clears the previous failure once the version is edited', async () => {
    stubRefusedPin()
    const { user, dialog, input } = await pin('latest')
    await within(dialog).findByRole('alert')

    await user.type(input, 'x')

    await waitFor(() => expect(within(dialog).queryByRole('alert')).not.toBeInTheDocument())
  })

  it('does not show a refusal that arrives after the version was edited', async () => {
    const release = stubHeldPin()
    const { user, dialog, input } = await pin('latest')

    await user.clear(input)
    await user.type(input, 'sha256:cccc')
    release(json(REFUSED, 422))

    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Save' })).toBeEnabled())
    expect(within(dialog).queryByRole('alert')).not.toBeInTheDocument()
  })

  it('still finishes a save when the version is edited while it is pending', async () => {
    const release = stubHeldPin()
    const onVersion = vi.fn()
    const { user, input } = await pin('sha256:cccc', onVersion)

    await user.type(input, 'd')
    release(new Response(null, { status: 204 }))

    await waitFor(() => expect(onVersion).toHaveBeenCalledWith('sha256:cccc'))
  })
})
