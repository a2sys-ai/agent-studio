import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { ApiToken } from '@/api/queries/apiTokens'
import { ApiTokensCard } from '@/routes/settings/ApiTokensCard'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { hoverTooltip } from '@/test/tooltip'
import { tr } from '@/test/tr'

const token = (name: string, over: Partial<ApiToken> = {}): ApiToken => ({
  id: `id-${name}`,
  name,
  hint: 'k3Pz',
  created_at: '2026-11-10T00:00:00',
  expires_at: '2999-01-01T00:00:00',
  last_used_at: null,
  ...over,
})

let client = createTestQueryClient()

function renderCard(
  initial: ApiToken[],
  post?: () => Response | Promise<Response>,
  list?: () => Response | Promise<Response>,
) {
  let stored = [...initial]
  const sent: { method: string; path: string; body: unknown }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input instanceof Request ? input : new Request(input)
      const path = new URL(request.url).pathname
      if (request.method === 'GET') return list ? list() : json(stored)
      const body = request.method === 'POST' ? await request.json() : null
      sent.push({ method: request.method, path, body })
      if (request.method === 'POST') {
        if (post) return post()
        const made = token((body as { name: string }).name, { hint: 'WXYZ' })
        stored = [...stored, made]
        return json({ ...made, token: 'ast_secretWXYZ' }, 201)
      }
      stored = stored.filter((row) => !path.endsWith(row.id))
      return new Response(null, { status: 204 })
    }),
  )
  // Rendered without TooltipProvider, like the app's Providers.
  client = createTestQueryClient()
  render(
    <QueryClientProvider client={client}>
      <ApiTokensCard />
    </QueryClientProvider>,
  )
  return sent
}

afterEach(() => vi.unstubAllGlobals())

describe('ApiTokensCard', () => {
  it('만든 token 의 값을 한 번 보이고 목록에는 뒤 4자만 둔다', async () => {
    const sent = renderCard([])

    expect(await screen.findByText('No API tokens yet')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))

    expect(await screen.findByText('ast_secretWXYZ')).toBeInTheDocument()
    expect(sent[0].body).toEqual({ name: 'laptop-cli', expires_in_days: 90 })
    expect(await screen.findByText('ast_••••WXYZ')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(screen.queryByText('ast_secretWXYZ')).not.toBeInTheDocument()
  })

  it('이름이 규칙에 맞지 않으면 보내지 않고, 서버가 거절한 이유를 보인다', async () => {
    const sent = renderCard([], () =>
      json(
        {
          code: 'token_name_taken',
          message: '같은 이름의 token 이 이미 있습니다. 다른 이름을 입력하세요.',
        },
        409,
      ),
    )

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'has space')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(screen.getByRole('alert')).toHaveTextContent('영문, 숫자, 점, 밑줄, 하이픈')
    expect(sent).toHaveLength(0)

    await userEvent.clear(screen.getByLabelText('Name'))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('같은 이름의 token')
  })

  it('좁은 폭에서는 표만 카드 안에서 가로로 밀린다', async () => {
    renderCard([token('laptop-cli')])

    const table = (await screen.findByText('laptop-cli')).closest('table')!
    expect(table.parentElement).toHaveClass('relative', 'overflow-x-auto')
    expect(table.closest('section')).toHaveClass('min-w-0')
  })

  it('응답 전에 Name 을 고쳐도 한 번만 만들고 원문을 보인다', async () => {
    let respond!: (response: Response) => void
    const sent = renderCard([], () => new Promise((resolve) => (respond = resolve)))

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    await userEvent.type(screen.getByLabelText('Name'), 'x')
    expect(screen.getByLabelText('Name')).toHaveValue('laptop-clix')
    expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled()
    respond(json({ ...token('laptop-cli', { hint: 'WXYZ' }), token: 'ast_secretWXYZ' }, 201))

    expect(await screen.findByText('ast_secretWXYZ')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(sent.filter((call) => call.method === 'POST')).toHaveLength(1)
  })

  it('응답 전에 Name 을 고치면 앞 이름의 거절 이유를 새 이름에 붙이지 않는다', async () => {
    let respond!: (response: Response) => void
    const sent = renderCard([], () => new Promise((resolve) => (respond = resolve)))

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    await userEvent.clear(screen.getByLabelText('Name'))
    await userEvent.type(screen.getByLabelText('Name'), 'desktop-cli')
    respond(json({ code: 'token_name_taken', message: '같은 이름의 token 이 이미 있습니다.' }, 409))

    await waitFor(() => expect(screen.getByRole('button', { name: 'Create' })).toBeEnabled())
    expect(screen.queryByText(/같은 이름의 token/)).not.toBeInTheDocument()
  })

  it('응답 전에 Name 을 고쳐도 이름과 무관한 거절 이유는 보인다', async () => {
    let respond!: (response: Response) => void
    const sent = renderCard([], () => new Promise((resolve) => (respond = resolve)))

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    await userEvent.type(screen.getByLabelText('Name'), 'x')
    respond(
      json({ code: 'validation_failed', message: 'Token 은 최대 5개까지 만들 수 있습니다.' }, 422),
    )

    expect(await screen.findByText('Token 은 최대 5개까지 만들 수 있습니다.')).toBeInTheDocument()
  })

  it('거절된 뒤 다시 만드는 중에 Name 을 고쳐도 원문을 보인다', async () => {
    const replies: ((response: Response) => void)[] = []
    renderCard([], () => new Promise((resolve) => replies.push(resolve)))

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(replies).toHaveLength(1))
    replies[0](
      json({ code: 'validation_failed', message: 'Token 은 최대 5개까지 만들 수 있습니다.' }, 422),
    )
    expect(await screen.findByText('Token 은 최대 5개까지 만들 수 있습니다.')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(replies).toHaveLength(2))
    await userEvent.type(screen.getByLabelText('Name'), 'x')
    expect(screen.queryByText('Token 은 최대 5개까지 만들 수 있습니다.')).not.toBeInTheDocument()
    replies[1](json({ ...token('laptop-cli', { hint: 'WXYZ' }), token: 'ast_secretWXYZ' }, 201))

    expect(await screen.findByText('ast_secretWXYZ')).toBeInTheDocument()
  })

  it('응답 전에 Name 을 고쳐도 이름과 무관한 409 는 보인다', async () => {
    let respond!: (response: Response) => void
    const sent = renderCard([], () => new Promise((resolve) => (respond = resolve)))

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    await userEvent.type(screen.getByLabelText('Name'), 'x')
    respond(new Response('<html>Conflict</html>', { status: 409 }))

    expect(await screen.findByRole('alert')).toBeInTheDocument()
  })

  it('빈 Name 의 오류는 Name 을 입력하면 사라진다', async () => {
    renderCard([])

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(screen.getByText(tr('settings.apiTokens.nameRequired'))).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Name'), 'l')
    expect(screen.queryByText(tr('settings.apiTokens.nameRequired'))).not.toBeInTheDocument()
  })

  it('목록을 불러오지 못하면 알린다', async () => {
    renderCard([], undefined, () => json({ code: 'internal', message: 'boom' }, 500))

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('settings.apiTokens.loadFailed'))
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(screen.queryByText('No API tokens yet')).not.toBeInTheDocument()
  })

  it('만든 뒤 목록을 다시 불러오지 못하면 빈 상태 대신 알린다', async () => {
    let fail = false
    renderCard([], undefined, () =>
      fail ? json({ code: 'internal', message: 'boom' }, 500) : json([]),
    )

    await userEvent.click(await screen.findByRole('button', { name: 'Create token' }))
    await userEvent.type(screen.getByLabelText('Name'), 'laptop-cli')
    fail = true
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))

    expect(await screen.findByText(tr('settings.apiTokens.loadFailed'))).toBeInTheDocument()
    expect(screen.queryByText('No API tokens yet')).not.toBeInTheDocument()
  })

  it('목록을 다시 불러오지 못해도 받아 둔 token 은 폐기할 수 있다', async () => {
    let fail = false
    const sent = renderCard([token('laptop-cli')], undefined, () =>
      fail ? json({ code: 'internal', message: 'boom' }, 500) : json([token('laptop-cli')]),
    )
    await screen.findByText('laptop-cli')
    fail = true
    await act(() => client.invalidateQueries())

    expect(await screen.findByText(tr('settings.apiTokens.loadFailed'))).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Revoke laptop-cli' }))
    await userEvent.click(screen.getByRole('button', { name: 'Confirm revoke' }))
    await waitFor(() => expect(sent).toContainEqual(expect.objectContaining({ method: 'DELETE' })))
  })

  it('화면을 연 채 만료 시각이 지나면 Expired 로 바꾸고 Create token 을 켠다', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.setSystemTime(new Date('2026-12-11T00:00:00Z'))
      renderCard([
        ...[0, 1, 2, 3].map((index) => token(`t${index}`)),
        token('soon', { expires_at: '2026-12-11T00:01:00' }),
      ])
      const row = (await screen.findByText('soon')).closest('tr')!
      expect(within(row).queryByText('Expired')).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Create token' })).toBeDisabled()

      await act(() => vi.advanceTimersByTimeAsync(61_000))
      expect(within(row).getByText('Expired')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Create token' })).toBeEnabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('타이머 상한(약 24.8일)보다 먼 만료도 그 시각에 Expired 로 바꾼다', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.setSystemTime(new Date('2026-12-11T00:00:00Z'))
      renderCard([token('month', { expires_at: '2027-01-10T00:00:00' })])
      const row = (await screen.findByText('month')).closest('tr')!

      await act(() => vi.advanceTimersByTimeAsync(29 * 24 * 3600_000))
      expect(within(row).queryByText('Expired')).not.toBeInTheDocument()
      await act(() => vi.advanceTimersByTimeAsync(24 * 3600_000 + 1000))
      expect(within(row).getByText('Expired')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('한 번 더 확인한 뒤 token 을 지운다', async () => {
    const sent = renderCard([token('laptop-cli')])

    await userEvent.click(await screen.findByRole('button', { name: 'Revoke laptop-cli' }))
    expect(sent).toHaveLength(0)
    await userEvent.click(screen.getByRole('button', { name: 'Confirm revoke' }))

    expect(await screen.findByText('No API tokens yet')).toBeInTheDocument()
    expect(sent[0]).toMatchObject({ method: 'DELETE', path: '/api/me/api-tokens/id-laptop-cli' })
  })

  it('만료 전인 token 이 다섯이면 만들기를 끄고, 만료된 것은 세지 않는다', async () => {
    const five = [0, 1, 2, 3, 4].map((index) => token(`t${index}`))
    renderCard([...five.slice(0, 4), token('old', { expires_at: '2020-01-01T00:00:00' })])

    const row = (await screen.findByText('old')).closest('tr')!
    expect(within(row).getByText('Expired')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create token' })).toBeEnabled()
  })

  it('만료 전인 token 이 다섯이면 Create token 이 꺼져 있고 상한을 tooltip 으로 알린다', async () => {
    renderCard([0, 1, 2, 3, 4].map((index) => token(`t${index}`)))

    await screen.findByText('t4')
    const create = screen.getByRole('button', { name: 'Create token' })
    expect(create).toBeDisabled()
    await hoverTooltip(create.parentElement!)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      tr('settings.apiTokens.full', { count: 5 }),
    )
  })

  it('목록을 받기 전에는 상한을 셀 수 없어 Create token 을 끄고 불러오는 중이라고 적는다', async () => {
    renderCard([], undefined, () => new Promise<Response>(() => {}))

    expect(await screen.findByText(tr('settings.apiTokens.loading'))).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create token' })).toBeDisabled()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('목록을 불러오지 못하면 상한을 셀 수 없어 Create token 을 끈다', async () => {
    renderCard([], undefined, () => json({ code: 'internal', message: 'boom' }, 500))

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('settings.apiTokens.loadFailed'))
    expect(screen.getByRole('button', { name: 'Create token' })).toBeDisabled()
  })
})
