import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ApiKey } from '@/api/queries/apiKeys'
import { ApiKeysCard } from '@/routes/settings/ApiKeysCard'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { tr } from '@/test/tr'

const PROXY_KEY: ApiKey = {
  provider: 'example-proxy',
  base_url: 'https://llm-proxy.example.com',
  key_hint: 'x7Jf',
  updated_at: '2026-07-28T09:00:00',
  in_use: [],
}

const OTHER_PROXY_KEY: ApiKey = {
  ...PROXY_KEY,
  provider: 'other-proxy',
  base_url: 'https://other-proxy.example.com',
}

const ANTHROPIC_KEY: ApiKey = {
  provider: 'anthropic',
  base_url: null,
  key_hint: 'Q4dA',
  updated_at: '2026-08-01T10:20:00',
  in_use: [],
  account_email: 'old@example.com',
}

/** Paths and bodies PUT received; cleared on each renderCard call. */
let puts: { path: string; body: unknown }[] = []

function renderCard(
  keys: ApiKey[],
  list: () => Response | Promise<Response> = () => json(keys),
  save: (path: string) => Response = (path) =>
    json({ ...PROXY_KEY, provider: path.split('/').at(-1)! }),
) {
  puts = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      if (request.method === 'GET') return list()
      const path = new URL(request.url).pathname
      puts.push({ path, body: await request.json() })
      return save(path)
    }),
  )
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <ApiKeysCard />
    </QueryClientProvider>,
  )
}

afterEach(() => vi.unstubAllGlobals())

describe('ApiKeysCard', () => {
  it('좁은 폭에서는 표만 카드 안에서 가로로 밀린다', async () => {
    renderCard([PROXY_KEY])

    const table = (await screen.findByRole('cell', { name: 'example-proxy' })).closest('table')!
    expect(table.parentElement).toHaveClass('relative', 'overflow-x-auto')
    expect(table.closest('section')).toHaveClass('min-w-0')
  })

  it('목록을 불러오지 못하면 알리고 다시 불러온다', async () => {
    let fail = true
    renderCard([PROXY_KEY], () =>
      fail ? json({ code: 'internal', message: 'boom' }, 500) : json([PROXY_KEY]),
    )

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(tr('settings.apiKeys.loadFailed'))
    fail = false
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('cell', { name: 'example-proxy' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('provider 이름을 바꾸면 자동으로 채운 Base URL 도 새 provider 의 값으로 바꾼다', async () => {
    renderCard([PROXY_KEY, OTHER_PROXY_KEY])
    await userEvent.click(await screen.findByRole('button', { name: /Add provider/ }))
    const provider = screen.getByLabelText('Provider')
    const baseUrl = screen.getByLabelText(/Base URL/, { selector: 'input' })

    await userEvent.type(provider, 'example-proxy')
    expect(baseUrl).toHaveValue('https://llm-proxy.example.com')
    await userEvent.clear(provider)
    await userEvent.type(provider, 'other-proxy')
    expect(baseUrl).toHaveValue('https://other-proxy.example.com')

    await userEvent.clear(provider)
    await userEvent.type(provider, 'openai')
    expect(baseUrl).toHaveValue('')
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-openai-secret',
    )
    await userEvent.click(screen.getByRole('button', { name: 'Verify and save' }))
    await waitFor(() => expect(puts).toHaveLength(1))
    expect(puts[0]).toEqual({
      path: '/api/me/api-keys/openai',
      body: { api_key: 'sk-openai-secret', base_url: null },
    })
  })

  it('직접 적은 Base URL 은 provider 이름을 바꿔도 그대로 둔다', async () => {
    renderCard([PROXY_KEY])
    await userEvent.click(await screen.findByRole('button', { name: /Add provider/ }))
    const baseUrl = screen.getByLabelText(/Base URL/, { selector: 'input' })

    await userEvent.type(baseUrl, 'https://mine.example.com')
    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')
    expect(baseUrl).toHaveValue('https://mine.example.com')
  })

  it('anthropic 키를 새 키로 교체하면 발급 이메일을 다시 받는다', async () => {
    renderCard([ANTHROPIC_KEY])
    const row = (await screen.findByRole('cell', { name: 'anthropic' })).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog')
    const email = within(dialog).getByLabelText('Issuing account')
    expect(email).toHaveValue('old@example.com')

    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-ant-other-account',
    )
    expect(email).toHaveValue('')
    expect(within(dialog).getByRole('button', { name: 'Verify and save' })).toBeDisabled()
    await userEvent.type(email, 'old@example.com')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Verify and save' }))
    await waitFor(() => expect(puts).toHaveLength(1))
    expect(puts[0].body).toEqual({
      api_key: 'sk-ant-other-account',
      base_url: null,
      account_email: 'old@example.com',
    })
  })

  it('anthropic 교체에서 넣은 새 키를 지우면 저장된 발급 이메일로 돌아간다', async () => {
    renderCard([ANTHROPIC_KEY])
    const row = (await screen.findByRole('cell', { name: 'anthropic' })).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog')
    const key = within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel'))

    await userEvent.type(key, 'sk-ant-other-account')
    expect(within(dialog).getByLabelText('Issuing account')).toHaveValue('')
    await userEvent.type(within(dialog).getByLabelText('Issuing account'), 'new@example.com')
    await userEvent.clear(key)
    expect(within(dialog).getByLabelText('Issuing account')).toHaveValue('old@example.com')
  })

  it('연결 실패 문구는 provider 이름을 바꿔도 확인을 보낸 provider 를 적는다', async () => {
    renderCard([], undefined, () => json({ code: 'upstream_error', message: 'boom' }, 502))
    await userEvent.click(await screen.findByRole('button', { name: /Add provider/ }))
    const dialog = await screen.findByRole('dialog')
    const provider = within(dialog).getByLabelText('Provider')
    await userEvent.type(provider, 'openai')
    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-wrong{Enter}',
    )

    const unreachable = tr('settings.apiKeyDialog.unreachable', { provider: 'openai' })
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(unreachable)
    await userEvent.clear(provider)
    await userEvent.type(provider, 'openrouter')
    expect(within(dialog).getByRole('alert')).toHaveTextContent(unreachable)

    await userEvent.click(within(dialog).getByRole('button', { name: 'Verify and save' }))
    await waitFor(() =>
      expect(within(dialog).getByRole('alert')).toHaveTextContent(
        tr('settings.apiKeyDialog.unreachable', { provider: 'openrouter' }),
      ),
    )
    expect(puts.map((put) => put.path)).toEqual([
      '/api/me/api-keys/openai',
      '/api/me/api-keys/openrouter',
    ])
  })

  it('연결 실패 문구는 교체에서 넣은 새 키를 지워도 그대로 둔다', async () => {
    renderCard([PROXY_KEY], undefined, () => json({ code: 'upstream_error', message: 'boom' }, 502))
    const row = (await screen.findByRole('cell', { name: 'example-proxy' })).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog')
    const key = within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel'))
    await userEvent.type(key, 'sk-wrong{Enter}')

    const unreachable = tr('settings.apiKeyDialog.unreachable', { provider: 'example-proxy' })
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(unreachable)
    await userEvent.clear(key)
    expect(within(dialog).getByRole('alert')).toHaveTextContent(unreachable)
  })

  it('확인 없이 보낸 저장이 실패하면 새 키를 넣어도 키 거부로 바꾸지 않는다', async () => {
    renderCard([PROXY_KEY], undefined, () =>
      json({ code: 'validation_error', message: 'boom' }, 422),
    )
    const row = (await screen.findByRole('cell', { name: 'example-proxy' })).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog')
    const provider = within(dialog).getByLabelText('Provider')
    await userEvent.clear(provider)
    await userEvent.type(provider, 'renamed-proxy{Enter}')

    const saveFailed = tr('settings.apiKeyDialog.saveFailed')
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(saveFailed)
    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-new',
    )
    expect(within(dialog).getByRole('alert')).toHaveTextContent(saveFailed)
  })

  it('목록이 늦게 와도 입력해 둔 등록 이름의 Base URL 을 채운다', async () => {
    let arrive!: () => void
    const gate = new Promise<void>((resolve) => (arrive = resolve))
    renderCard([], async () => {
      await gate
      return json([PROXY_KEY])
    })
    await userEvent.click(screen.getByRole('button', { name: /Add provider/ }))
    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')
    arrive()

    await waitFor(() =>
      expect(screen.getByLabelText(/Base URL/, { selector: 'input' })).toHaveValue(
        'https://llm-proxy.example.com',
      ),
    )
  })

  it('발급 이메일을 적은 뒤 키를 바꾸면 이메일을 다시 받는다', async () => {
    renderCard([ANTHROPIC_KEY])
    const row = (await screen.findByRole('cell', { name: 'anthropic' })).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog')
    const key = within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel'))
    const email = within(dialog).getByLabelText('Issuing account')

    await userEvent.type(key, 'sk-ant-account-a')
    await userEvent.type(email, 'a@example.com')
    expect(email).toHaveValue('a@example.com')
    await userEvent.type(key, '-b')
    expect(email).toHaveValue('')
    expect(within(dialog).getByRole('button', { name: 'Verify and save' })).toBeDisabled()
  })

  it('새 키를 넣은 뒤 이름을 anthropic 으로 바꿔도 저장된 발급 이메일을 쓰지 않는다', async () => {
    renderCard([{ ...PROXY_KEY, provider: 'claude-proxy', account_email: 'old@example.com' }])
    const row = (await screen.findByRole('cell', { name: 'claude-proxy' })).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'Replace' }))
    const dialog = await screen.findByRole('dialog')

    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-ant-other-account',
    )
    const provider = within(dialog).getByLabelText('Provider')
    await userEvent.clear(provider)
    await userEvent.type(provider, 'anthropic')
    expect(within(dialog).getByLabelText('Issuing account')).toHaveValue('')
  })

  it('목록을 받기 전에는 불러오는 중이라고 적고, 덮어쓰는지 모르는 추가를 보내지 않는다', async () => {
    renderCard([PROXY_KEY], () => new Promise<Response>(() => {}))

    expect(await screen.findByText(tr('settings.apiKeys.loading'))).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Add provider' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Provider'), 'example-proxy')
    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-new{Enter}',
    )

    expect(within(dialog).getByText(tr('settings.apiKeys.uncheckedLoading'))).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Verify and save' })).toBeDisabled()
    expect(puts).toEqual([])
  })

  it('목록을 불러오지 못하면 덮어쓰는지 모르는 추가를 보내지 않는다', async () => {
    renderCard([PROXY_KEY], () => json({ code: 'internal', message: 'boom' }, 500))

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('settings.apiKeys.loadFailed'))
    await userEvent.click(screen.getByRole('button', { name: 'Add provider' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Provider'), 'example-proxy')
    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-new{Enter}',
    )

    expect(within(dialog).getByText(tr('settings.apiKeys.uncheckedFailed'))).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Verify and save' })).toBeDisabled()
    expect(puts).toEqual([])
  })
})
