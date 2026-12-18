import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'

import type { Runtime } from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import { createQueryClient } from '@/app/queryClient'
import i18n from '@/i18n'
import { AddAgentDialog } from '@/routes/experiments/AgentDialogs'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { chooseOption, optionNames } from '@/test/select'
import { SIGNED_IN_ME } from '@/test/setup'

const EXPERIMENT: Experiment = {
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

const RUNTIMES = [
  { name: 'pi', requires_repo: true, takes_version: false, takes_entry_file: false },
  { name: 'mini-swe-agent', requires_repo: false, takes_version: true, takes_entry_file: false },
  { name: 'terminus-2', requires_repo: false, takes_version: false, takes_entry_file: false },
  { name: 'deepseek-harness', requires_repo: true, takes_version: false, takes_entry_file: true },
  { name: 'acp', requires_repo: true, takes_version: false, takes_entry_file: true },
] as Runtime[]

let unexpected: string[]
let created: unknown[]
let branchesResponse: (repo: string | null) => Response

beforeEach(() => {
  unexpected = []
  created = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(String(input), init)
      const url = new URL(request.url)
      const call = `${request.method} ${url.pathname}`
      if (call === 'GET /api/auth/me') return json(SIGNED_IN_ME)
      if (call === 'GET /api/runtimes') return json(RUNTIMES)
      if (call === 'GET /api/agents') return json([])
      if (call === 'GET /api/github/branches') return branchesResponse(url.searchParams.get('repo'))
      if (call === 'POST /api/experiments/x1/agents') {
        created.push(await request.json())
        return json({}, 201)
      }
      unexpected.push(call)
      return json({ detail: 'unexpected request' }, 500)
    }),
  )
})

it('starts on terminus-2 even when the server lists another runtime first', async () => {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <AddAgentDialog experiment={EXPERIMENT} onClose={() => {}} onLinked={() => {}} />
    </QueryClientProvider>,
  )

  const runtime = screen.getByRole('combobox', { name: 'Runtime' })
  await waitFor(() => expect(runtime).toHaveTextContent('terminus-2'))
  expect(screen.queryByPlaceholderText('owner/repo')).not.toBeInTheDocument()
  expect(unexpected).toEqual([])
})

it('lists runtimes by name only, without the internal kind or unlisted runtimes', async () => {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <AddAgentDialog experiment={EXPERIMENT} onClose={() => {}} onLinked={() => {}} />
    </QueryClientProvider>,
  )

  const runtime = screen.getByRole('combobox', { name: 'Runtime' })
  await waitFor(() => expect(runtime).toHaveTextContent('terminus-2'))
  expect(runtime).toHaveTextContent(/^terminus-2$/)
  expect(await optionNames('Runtime')).toEqual(['pi', 'ACP agent', 'mini-swe-agent', 'terminus-2'])
})

it('groups runtimes by whether they need a repository, in the order the server lists them', async () => {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <AddAgentDialog experiment={EXPERIMENT} onClose={() => {}} onLinked={() => {}} />
    </QueryClientProvider>,
  )

  const runtime = screen.getByRole('combobox', { name: 'Runtime' })
  await waitFor(() => expect(runtime).toHaveTextContent('terminus-2'))
  await userEvent.click(runtime)
  const groups = within(await screen.findByRole('listbox')).getAllByRole('group')
  const optionsOf = (group: HTMLElement) =>
    within(group)
      .getAllByRole('option')
      .map((o) => o.textContent)

  expect(groups.map((group) => group.getAttribute('aria-labelledby'))).toEqual([
    screen.getByText('Your repository').id,
    screen.getByText('Built into Harbor').id,
  ])
  expect(optionsOf(groups[0])).toEqual(['pi', 'ACP agent'])
  expect(optionsOf(groups[1])).toEqual(['mini-swe-agent', 'terminus-2'])
})

const text = (key: string, options: { count?: number } = {}) =>
  i18n.t(`experiments.agentDialogs.${key}`, options)

const BAD_GATEWAY = () =>
  json({ code: 'bad_gateway', message: 'GitHub could not be reached.' }, 502)

async function enterRepo(client = createTestQueryClient()) {
  render(
    <QueryClientProvider client={client}>
      <AddAgentDialog experiment={EXPERIMENT} onClose={() => {}} onLinked={() => {}} />
    </QueryClientProvider>,
  )
  await userEvent.type(await screen.findByLabelText('Name'), 'my-agent')
  await waitFor(() =>
    expect(screen.getByRole('combobox', { name: 'Runtime' })).toHaveTextContent('terminus-2'),
  )
  await chooseOption('Runtime', /^pi/)
  await userEvent.type(screen.getByPlaceholderText('owner/repo'), 'acme/agent')
}

it('says to try again later when the branch list cannot be fetched', async () => {
  branchesResponse = BAD_GATEWAY
  await enterRepo()

  expect(await screen.findByText(text('branchesFailed'))).toBeInTheDocument()
  const branch = screen.getByRole('combobox', { name: 'Branch' })
  expect(branch).toHaveTextContent(text('branchPlaceholder'))
  expect(branch).not.toHaveTextContent(text('repoFirst'))
  expect(branch).toBeDisabled()
  expect(screen.queryByText(text('repoNotFound'))).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Add agent' })).toBeDisabled()
})

it('says the repo was not found when the server answers 422', async () => {
  branchesResponse = () => json({ code: 'not_found', message: 'Repository not found.' }, 422)
  await enterRepo()

  expect(await screen.findByText(text('repoNotFound'))).toBeInTheDocument()
  expect(screen.queryByText(text('branchesFailed'))).not.toBeInTheDocument()
  const branch = screen.getByRole('combobox', { name: 'Branch' })
  expect(branch).toHaveTextContent(text('repoFirst'))
  expect(branch).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Add agent' })).toBeDisabled()
})

it('keeps the loaded branch list when a later refetch fails', async () => {
  branchesResponse = () => json(['main', 'develop'])
  const client = createTestQueryClient()
  await enterRepo(client)
  const loaded = text('branchesLoaded', { count: 2 })
  expect(await screen.findByText(loaded)).toBeInTheDocument()

  branchesResponse = BAD_GATEWAY
  await act(() => client.refetchQueries({ queryKey: ['github-branches', 'acme/agent'] }))
  // Query observers notify on the next tick, so let the dialog render the failed refetch.
  await act(() => new Promise((resolve) => setTimeout(resolve, 0)))
  expect(client.getQueryState(['github-branches', 'acme/agent'])?.status).toBe('error')

  expect(screen.getByText(loaded)).toBeInTheDocument()
  expect(screen.queryByText(text('branchesFailed'))).not.toBeInTheDocument()
  expect(screen.getByRole('combobox', { name: 'Branch' })).toBeEnabled()
})

it('clears the failure and enables Branch after switching to a repo that answers', async () => {
  branchesResponse = BAD_GATEWAY
  await enterRepo()
  expect(await screen.findByText(text('branchesFailed'))).toBeInTheDocument()

  branchesResponse = (repo) => (repo === 'acme/agent-2' ? json(['main']) : BAD_GATEWAY())
  await userEvent.type(screen.getByPlaceholderText('owner/repo'), '-2')

  expect(await screen.findByText(text('branchesLoaded', { count: 1 }))).toBeInTheDocument()
  expect(screen.queryByText(text('branchesFailed'))).not.toBeInTheDocument()
  expect(screen.getByRole('combobox', { name: 'Branch' })).toBeEnabled()
})

it('registers the acp runtime when ACP agent is chosen', async () => {
  branchesResponse = () => json(['main'])
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <AddAgentDialog experiment={EXPERIMENT} onClose={() => {}} onLinked={() => {}} />
    </QueryClientProvider>,
  )
  await userEvent.type(await screen.findByLabelText('Name'), 'my-agent')
  await waitFor(() =>
    expect(screen.getByRole('combobox', { name: 'Runtime' })).toHaveTextContent('terminus-2'),
  )
  await chooseOption('Runtime', 'ACP agent')
  expect(screen.getByRole('combobox', { name: 'Runtime' })).toHaveTextContent(/^ACP agent$/)
  await userEvent.type(screen.getByPlaceholderText('owner/repo'), 'acme/agent')
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Branch' })).toBeEnabled())
  await chooseOption('Branch', 'main')
  const entryFile = screen.getByLabelText('Entry file')
  await userEvent.clear(entryFile)
  await userEvent.type(entryFile, 'worker.py')
  await userEvent.click(screen.getByRole('button', { name: 'Add agent' }))

  await waitFor(() => expect(created).toHaveLength(1))
  expect(created[0]).toMatchObject({
    name: 'my-agent',
    runtime: 'acp',
    repo: 'acme/agent',
    entry_file: 'worker.py',
  })
  expect(unexpected).toEqual([])
})
