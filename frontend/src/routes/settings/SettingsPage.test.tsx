import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import type { ApiKey } from '@/api/queries/apiKeys'
import { createQueryClient } from '@/app/queryClient'
import { RequireAuth } from '@/app/RequireAuth'
import { settingsExtensions } from '@/auth/extensions'
import { SettingsPage } from '@/routes/settings/SettingsPage'
import { dottedDate } from '@/routes/workflows/format'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr } from '@/test/tr'

const passwordInstalled = settingsExtensions.length > 0

const ANTHROPIC_KEY: ApiKey = {
  provider: 'anthropic',
  base_url: null,
  key_hint: 'Q4dA',
  updated_at: '2026-08-01T10:20:00',
  in_use: [],
}

const PROXY_KEY: ApiKey = {
  provider: 'example-proxy',
  base_url: 'https://llm-proxy.example.com',
  key_hint: 'x7Jf',
  updated_at: '2026-07-28T09:00:00',
  in_use: ['nightly-report'],
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

/** Mimic only the paths this screen calls; after a successful save, later GETs carry that key.
 * Unknown requests throw visibly. */
/** Bodies stubApi's PUT received; cleared on each stubApi call. */
let putBodies: unknown[] = []

function stubApi({
  keys = [] as ApiKey[],
  put = null as ((request: Request) => Response) | null,
  remove = () => new Response(null, { status: 204 }),
  signedInWith = 'google' as 'google' | 'password',
  role = 'member' as 'owner' | 'admin' | 'member' | 'viewer',
} = {}) {
  const stored = [...keys]
  putBodies = []
  const fetch = vi.fn(async (input: RequestInfo | URL) => {
    const request = input instanceof Request ? input : new Request(input)
    const url = new URL(request.url)

    if (url.pathname === '/api/me/api-keys' && request.method === 'GET') return json(stored)
    if (url.pathname.startsWith('/api/me/api-keys/') && request.method === 'PUT') {
      if (put) return put(request)
      const body = (await request.json()) as {
        api_key: string | null
        base_url: string | null
        rename_to?: string
      }
      putBodies.push(body)
      const path = url.pathname.split('/').pop()!
      const before = stored.findIndex((key) => key.provider === path)
      const saved: ApiKey = {
        provider: body.rename_to ?? path,
        base_url: body.base_url ?? null,
        key_hint: body.api_key ? body.api_key.slice(-4) : stored[before].key_hint,
        updated_at: '2026-08-04T23:00:00',
        in_use: [],
      }
      if (before >= 0) stored[before] = saved
      else stored.push(saved)
      return json(saved)
    }
    if (url.pathname.startsWith('/api/me/api-keys/') && request.method === 'DELETE') return remove()
    if (url.pathname === '/api/auth/me')
      return json({ ...SIGNED_IN_ME, role, signed_in_with: signedInWith })
    if (url.pathname === '/api/auth/methods') return json({ methods: ['google', 'password'] })
    if (url.pathname.startsWith('/api/auth/pass') && request.method === 'GET')
      return json({ changed_at: '2026-12-01T00:00:00' })
    if (url.pathname.startsWith('/api/auth/pass') && request.method === 'POST') {
      const body = (await request.json()) as { current_password: string }
      if (body.current_password === 'wrong')
        return json(
          {
            code: 'validation_failed',
            message: 'The current password is incorrect. Check it and try again.',
            request_id: 'r',
            detail: [
              {
                loc: ['body', 'current_password'],
                msg: 'The current password is incorrect. Check it and try again.',
                type: 'value_error',
              },
            ],
          },
          422,
        )
      return new Response(null, { status: 204 })
    }
    // Called by the Studio API Tokens card on the same screen; ApiTokensCard.test.tsx covers the
    // card itself.
    if (url.pathname === '/api/me/api-tokens' && request.method === 'GET') return json([])
    throw new Error(`stub 되지 않은 요청: ${request.method} ${url.pathname}`)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

/** The first request of the given method among those the stub fetch received. */
function requestOf(fetch: ReturnType<typeof stubApi>, method: string): Request | undefined {
  return fetch.mock.calls
    .map(([input]) => (input instanceof Request ? input : new Request(input)))
    .find((request) => request.method === method)
}

function renderPage() {
  render(
    <MemoryRouter initialEntries={['/settings']}>
      <QueryClientProvider client={createQueryClient()}>
        <SettingsPage />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

async function openAddForm() {
  await userEvent.click(await screen.findByRole('button', { name: /Add provider/ }))
}

/** A provider row of the API Keys table; the first cell is the provider name. */
async function keyRow(provider: string) {
  const cell = await screen.findByRole('cell', { name: provider })
  return cell.closest('tr')!
}

async function openReplace(provider: string) {
  await userEvent.click(within(await keyRow(provider)).getByRole('button', { name: 'Replace' }))
  return screen.findByRole('dialog')
}

describe('SettingsPage', () => {
  it.each([
    ['owner', true],
    ['admin', true],
    ['member', false],
    ['viewer', false],
  ] as const)('shows the Admin label above the title to %s: %s', async (role, shown) => {
    stubApi({ role })
    // As in the app, RequireAuth renders the page only after the signed-in profile has loaded.
    render(
      <MemoryRouter initialEntries={['/settings']}>
        <QueryClientProvider client={createQueryClient()}>
          <RequireAuth>
            <SettingsPage />
          </RequireAuth>
        </QueryClientProvider>
      </MemoryRouter>,
    )

    const title = await screen.findByRole('heading', { level: 1, name: 'User Settings' })
    const header = title.closest('header')!
    if (shown) expect(within(header).getByText('Admin')).toBeInTheDocument()
    else expect(within(header).queryByText('Admin')).not.toBeInTheDocument()
  })

  it('등록된 키를 등록 순서대로 열 제목이 있는 표로 보여 준다', async () => {
    stubApi({ keys: [ANTHROPIC_KEY, PROXY_KEY] })
    renderPage()

    const table = (await keyRow('anthropic')).closest('table')!
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map((th) => th.textContent),
    ).toEqual(['Provider', 'Key', 'Base URL', 'Saved', 'Actions'])
    const rows = within(table).getAllByRole('row').slice(1)
    expect(rows.map((row) => within(row).getAllByRole('cell')[0].textContent)).toEqual([
      'anthropic',
      'example-proxy',
    ])
    expect(within(rows[0]).getByText('••••Q4dA')).toBeInTheDocument()
    expect(
      within(rows[0]).getByText(
        tr('settings.apiKeys.defaultBaseUrl', { url: 'https://api.anthropic.com' }),
      ),
    ).toBeInTheDocument()
    expect(within(rows[0]).getByText(dottedDate(ANTHROPIC_KEY.updated_at))).toBeInTheDocument()
    expect(within(rows[1]).getByText('https://llm-proxy.example.com')).toBeInTheDocument()
  })

  it('키가 없으면 빈 상태를 보여 준다', async () => {
    stubApi()
    renderPage()

    expect(await screen.findByText('No API keys yet')).toBeInTheDocument()
  })

  it('provider 이름을 입력해 새 키를 추가한다', async () => {
    const fetch = stubApi()
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-proxy-secret-x7Jf',
    )
    await userEvent.type(
      screen.getByLabelText(/Base URL/, { selector: 'input' }),
      'https://llm-proxy.example.com',
    )
    await userEvent.click(screen.getByRole('button', { name: 'Verify and save' }))

    expect(await keyRow('example-proxy')).toBeInTheDocument()
    const putCall = requestOf(fetch, 'PUT')
    expect(new URL(putCall!.url).pathname).toBe('/api/me/api-keys/example-proxy')
    expect(putBodies).toEqual([
      { api_key: 'sk-proxy-secret-x7Jf', base_url: 'https://llm-proxy.example.com' },
    ])
  })

  it('이미 등록한 이름을 넣으면 덮어쓴다고 알리고 저장된 Base URL 을 채운다', async () => {
    stubApi({ keys: [PROXY_KEY] })
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')

    expect(screen.getByText(tr('settings.apiKeyDialog.overwrite'))).toBeInTheDocument()
    expect(screen.getByLabelText(/Base URL/, { selector: 'input' })).toHaveValue(
      'https://llm-proxy.example.com',
    )
  })

  it('모르는 provider 는 Base URL 없이 저장할 수 없다', async () => {
    stubApi()
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-proxy-secret',
    )

    expect(screen.getByRole('button', { name: 'Verify and save' })).toBeDisabled()
  })

  it('알려진 provider 는 Base URL 없이도 저장한다', async () => {
    const fetch = stubApi()
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'anthropic')
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-ant-secret-Q4dA',
    )
    await userEvent.type(screen.getByLabelText('Issuing account'), 'issuer@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Verify and save' }))

    expect(await keyRow('anthropic')).toBeInTheDocument()
    expect(new URL(requestOf(fetch, 'PUT')!.url).pathname).toBe('/api/me/api-keys/anthropic')
    expect(putBodies).toEqual([
      { api_key: 'sk-ant-secret-Q4dA', base_url: null, account_email: 'issuer@example.com' },
    ])
  })

  it('anthropic 키는 발급 계정 이메일을 함께 받는다', async () => {
    stubApi()
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'anthropic')
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-ant-secret-Q4dA',
    )
    const email = screen.getByLabelText('Issuing account')
    await userEvent.type(email, 'a b@c')
    expect(screen.getByRole('button', { name: 'Verify and save' })).toBeDisabled()
    await userEvent.clear(email)
    await userEvent.type(email, 'issuer@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Verify and save' }))

    await waitFor(() => expect(putBodies).toHaveLength(1))
    expect(putBodies[0]).toEqual({
      api_key: 'sk-ant-secret-Q4dA',
      base_url: null,
      account_email: 'issuer@example.com',
    })
  })

  it('anthropic 키는 발급 계정 칸이 비면 저장할 수 없다', async () => {
    stubApi()
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'anthropic')
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-ant-secret-Q4dA',
    )
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.baseUrlOptional')),
      'https://gateway.invalid',
    )
    expect(screen.getByRole('button', { name: 'Verify and save' })).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Issuing account'), '   ')
    expect(screen.getByRole('button', { name: 'Verify and save' })).toBeDisabled()
  })

  it('발급 계정 없이 저장된 키는 이메일을 채워야 교체된다', async () => {
    stubApi({ keys: [ANTHROPIC_KEY] })
    renderPage()
    const dialog = await openReplace('anthropic')

    expect(within(dialog).getByLabelText('Issuing account')).toHaveValue('')
    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-ant-rotated-x9Zq',
    )
    expect(within(dialog).getByRole('button', { name: 'Verify and save' })).toBeDisabled()
  })

  it('발급 계정 없이 저장된 키의 이름만 anthropic 으로 바꾸는 교체도 저장할 수 없다', async () => {
    stubApi({ keys: [{ ...PROXY_KEY, base_url: 'https://api.anthropic.com' }] })
    renderPage()
    const dialog = await openReplace('example-proxy')

    const provider = within(dialog).getByLabelText('Provider')
    await userEvent.clear(provider)
    await userEvent.type(provider, 'anthropic')
    expect(within(dialog).getByLabelText('Issuing account')).toHaveValue('')
    expect(within(dialog).getByRole('button', { name: /Save/ })).toBeDisabled()
  })

  it('발급 계정 없이 저장된 anthropic 키의 이름만 바꾸는 교체도 이메일을 채워야 저장된다', async () => {
    stubApi({ keys: [ANTHROPIC_KEY] })
    renderPage()
    const dialog = await openReplace('anthropic')

    const provider = within(dialog).getByLabelText('Provider')
    await userEvent.clear(provider)
    await userEvent.type(provider, 'anthropic-old')
    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.baseUrlRequired')),
      'https://api.anthropic.com',
    )
    expect(within(dialog).getByLabelText('Issuing account')).toHaveValue('')
    expect(within(dialog).getByRole('button', { name: /save/i })).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Issuing account'), 'issuer@example.com')
    expect(within(dialog).getByRole('button', { name: /save/i })).toBeEnabled()
  })

  it('anthropic 이 아닌 provider 는 발급 계정 칸이 없고 보내지도 않는다', async () => {
    stubApi({ keys: [PROXY_KEY] })
    renderPage()
    const dialog = await openReplace('example-proxy')

    expect(within(dialog).queryByLabelText('Issuing account')).not.toBeInTheDocument()
  })

  it('교체에서 발급 계정만 바꾸면 키 확인 없이 Save 로 저장한다', async () => {
    stubApi({ keys: [{ ...ANTHROPIC_KEY, account_email: 'old@example.com' }] })
    renderPage()
    const dialog = await openReplace('anthropic')

    const email = within(dialog).getByLabelText('Issuing account')
    expect(email).toHaveValue('old@example.com')
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.clear(email)
    await userEvent.type(email, 'new@example.com')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(putBodies).toHaveLength(1))
    expect(putBodies[0]).toEqual({
      api_key: null,
      base_url: null,
      account_email: 'new@example.com',
    })
  })

  it('provider 가 키를 거부하면 에러가 보이고 대화상자가 남는다', async () => {
    stubApi({
      put: () =>
        json({ code: 'validation_failed', message: 'The provider rejected this API key.' }, 422),
    })
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'anthropic')
    await userEvent.type(screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')), 'sk-bad')
    await userEvent.type(screen.getByLabelText('Issuing account'), 'issuer@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Verify and save' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      tr('settings.apiKeyDialog.keyRejected', { provider: 'anthropic' }),
    )
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it.each([
    ['private_base_url', 'settings.apiKeyDialog.privateBaseUrl'],
    ['invalid_base_url', 'settings.apiKeyDialog.invalidBaseUrl'],
  ])('blames the Base URL, not the key, when the server refuses it with %s', async (code, key) => {
    stubApi({ put: () => json({ code, message: 'refused' }, 422) })
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')
    await userEvent.type(screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')), 'sk-proxy')
    await userEvent.type(
      screen.getByLabelText(/Base URL/, { selector: 'input' }),
      'http://10.0.0.5:4000',
    )
    await userEvent.click(screen.getByRole('button', { name: 'Verify and save' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(tr(key))
    expect(alert).not.toHaveTextContent(
      tr('settings.apiKeyDialog.keyRejected', { provider: 'example-proxy' }),
    )
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('does not treat an inherited property name as a Base URL refusal code', async () => {
    stubApi({ put: () => json({ code: '__proto__', message: 'boom' }, 500) })
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')
    await userEvent.type(screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')), 'sk-proxy')
    await userEvent.type(
      screen.getByLabelText(/Base URL/, { selector: 'input' }),
      'https://llm-proxy.example.com',
    )
    await userEvent.click(screen.getByRole('button', { name: 'Verify and save' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      tr('settings.apiKeyDialog.saveFailed'),
    )
  })

  it('삭제는 재확인을 거쳐 DELETE 를 보낸다', async () => {
    const fetch = stubApi({ keys: [ANTHROPIC_KEY] })
    renderPage()

    const row = await keyRow('anthropic')
    await userEvent.click(within(row).getByRole('button', { name: 'Delete' }))
    await userEvent.click(within(row).getByRole('button', { name: /Confirm delete/ }))

    expect(new URL(requestOf(fetch, 'DELETE')!.url).pathname).toBe('/api/me/api-keys/anthropic')
  })

  it('교체에서 새 키만 넣으면 지금 이름으로 검증해 저장한다', async () => {
    const fetch = stubApi({ keys: [PROXY_KEY] })
    renderPage()
    const dialog = await openReplace('example-proxy')

    expect(within(dialog).getByLabelText('Provider')).toHaveValue('example-proxy')
    await userEvent.type(
      within(dialog).getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-proxy-rotated-z9Kw',
    )
    await userEvent.click(within(dialog).getByRole('button', { name: 'Verify and save' }))

    expect(new URL(requestOf(fetch, 'PUT')!.url).pathname).toBe('/api/me/api-keys/example-proxy')
    await waitFor(() => expect(putBodies).toHaveLength(1))
    expect(putBodies[0]).toEqual({
      api_key: 'sk-proxy-rotated-z9Kw',
      base_url: 'https://llm-proxy.example.com',
    })
  })

  it('이름만 바꾸면 키 없이 Save 로 저장하고 쓰는 워크플로우를 알린다', async () => {
    const fetch = stubApi({ keys: [PROXY_KEY] })
    renderPage()
    const dialog = await openReplace('example-proxy')

    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
    const name = within(dialog).getByLabelText('Provider')
    await userEvent.clear(name)
    await userEvent.type(name, 'example-gw')

    expect(
      within(dialog).getByText(
        tr('settings.apiKeyDialog.renameWorkflows', {
          count: 1,
          names: 'nightly-report',
          provider: 'example-gw',
        }),
      ),
    ).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))

    expect(await keyRow('example-gw')).toBeInTheDocument()
    expect(new URL(requestOf(fetch, 'PUT')!.url).pathname).toBe('/api/me/api-keys/example-proxy')
    expect(putBodies).toEqual([
      { api_key: null, base_url: 'https://llm-proxy.example.com', rename_to: 'example-gw' },
    ])
  })

  it('이미 등록한 다른 이름으로는 바꿀 수 없다', async () => {
    stubApi({ keys: [ANTHROPIC_KEY, PROXY_KEY] })
    renderPage()
    const dialog = await openReplace('example-proxy')

    const name = within(dialog).getByLabelText('Provider')
    await userEvent.clear(name)
    await userEvent.type(name, 'anthropic')

    expect(within(dialog).getByText(tr('settings.apiKeyDialog.nameTaken'))).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: /save/i })).toBeDisabled()
  })

  it('스킴 없는 Base URL 로는 저장할 수 없다', async () => {
    stubApi()
    renderPage()
    await openAddForm()

    await userEvent.type(screen.getByLabelText('Provider'), 'example-proxy')
    await userEvent.type(
      screen.getByLabelText(tr('settings.apiKeyDialog.keyLabel')),
      'sk-proxy-secret',
    )
    await userEvent.type(
      screen.getByLabelText(/Base URL/, { selector: 'input' }),
      'llm-proxy.example.com',
    )

    expect(screen.getByRole('button', { name: 'Verify and save' })).toBeDisabled()
  })

  it('삭제가 실패하면 에러가 보인다', async () => {
    stubApi({
      keys: [ANTHROPIC_KEY],
      remove: () =>
        json({ code: 'internal_error', message: 'The request could not be processed.' }, 500),
    })
    renderPage()

    const row = await keyRow('anthropic')
    await userEvent.click(within(row).getByRole('button', { name: 'Delete' }))
    await userEvent.click(within(row).getByRole('button', { name: /Confirm delete/ }))

    expect(await within(row).findByRole('alert')).toHaveTextContent(/삭제하지 못했습니다/)
  })

  describe('Password section', () => {
    it('is absent for a person who signed in with Google', async () => {
      stubApi({ signedInWith: 'google' })
      renderPage()

      await screen.findByRole('heading', { name: 'Studio API Tokens' })
      expect(screen.queryByRole('heading', { name: 'Password' })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Change password' })).not.toBeInTheDocument()
    })

    it.skipIf(!passwordInstalled)(
      'shows when it was last changed to a person who signed in with a password',
      async () => {
        stubApi({ signedInWith: 'password' })
        renderPage()

        expect(await screen.findByRole('heading', { name: 'Password' })).toBeInTheDocument()
        expect(await screen.findByText('2026.12.01')).toBeInTheDocument()
      },
    )

    it.skipIf(!passwordInstalled)(
      'puts the server message under the current password after a 422',
      async () => {
        stubApi({ signedInWith: 'password' })
        renderPage()

        await userEvent.click(await screen.findByRole('button', { name: 'Change password' }))
        const dialog = await screen.findByRole('dialog')
        await userEvent.type(within(dialog).getByLabelText('Current password'), 'wrong')
        await userEvent.type(
          within(dialog).getByLabelText('New password'),
          'a brand new passphrase',
        )
        await userEvent.click(within(dialog).getByRole('button', { name: 'Change password' }))

        const alert = await within(dialog).findByRole('alert')
        expect(alert).toHaveTextContent(
          'The current password is incorrect. Check it and try again.',
        )
        expect(
          within(dialog).getByLabelText('Current password').closest('[data-slot=field]'),
        ).toContainElement(alert)
        expect(dialog).toBeInTheDocument()
      },
    )

    it.skipIf(!passwordInstalled)('closes after a successful change', async () => {
      stubApi({ signedInWith: 'password' })
      renderPage()

      await userEvent.click(await screen.findByRole('button', { name: 'Change password' }))
      const dialog = await screen.findByRole('dialog')
      await userEvent.type(within(dialog).getByLabelText('Current password'), 'right one here')
      await userEvent.type(within(dialog).getByLabelText('New password'), 'a brand new passphrase')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Change password' }))

      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    })
  })
})
