import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import i18n from '@/i18n'
import { LoginPage } from '@/routes/LoginPage'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { tr } from '@/test/tr'

function renderAt(path: string) {
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <LoginPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function stubMethods(response: () => Response) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      if (url.includes('/api/auth/methods')) return response()
      throw new Error(`unstubbed request: ${url}`)
    }),
  )
}

describe('LoginPage', () => {
  it('로그인 제목이 있다', () => {
    renderAt('/login')

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(tr('common.login.title'))
  })

  it('받지 않는 계정이면 허용된 계정으로 다시 들어오라고 안내한다', () => {
    renderAt('/login?error=not_allowed')

    expect(screen.getByRole('alert')).toHaveTextContent(tr('common.login.reasonNotAllowed'))
  })

  it('treats an error code that only matches an inherited property as an invalid request', () => {
    renderAt('/login?error=toString')

    expect(screen.getByRole('alert')).toHaveTextContent(tr('common.login.reasonInvalidRequest'))
  })

  it('Google 과 GitHub 로그인 링크가 각자 서버 경로로 나간다', async () => {
    renderAt('/login')

    expect(
      await screen.findByRole('link', { name: tr('common.login.continueGoogle') }),
    ).toHaveAttribute('href', '/api/auth/login')
    expect(screen.getByRole('link', { name: tr('common.login.continueGitHub') })).toHaveAttribute(
      'href',
      '/api/auth/github/login',
    )
  })

  it('tells people to ask an administrator when a sign-in method is not available', () => {
    renderAt('/login?error=unavailable')

    expect(screen.getByRole('alert')).toHaveTextContent(tr('common.login.reasonUnavailable'))
  })

  it('shows no Google button when the server lists only github', async () => {
    stubMethods(() => json({ methods: ['github'] }))

    renderAt('/login')

    expect(
      await screen.findByRole('link', { name: tr('common.login.continueGitHub') }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('link', { name: tr('common.login.continueGoogle') }),
    ).not.toBeInTheDocument()
  })

  it('shows no GitHub button when the server lists only google', async () => {
    stubMethods(() => json({ methods: ['google'] }))

    renderAt('/login')

    expect(
      await screen.findByRole('link', { name: tr('common.login.continueGoogle') }),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('link', { name: tr('common.login.continueGitHub') }),
    ).not.toBeInTheDocument()
  })

  it('says so when the sign-in options cannot be loaded', async () => {
    stubMethods(() => new Response('boom', { status: 500 }))

    renderAt('/login')

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.login.loadFailed'))
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('shows no Password field when the server lists only google', async () => {
    stubMethods(() => json({ methods: ['google'] }))

    renderAt('/login')

    expect(
      await screen.findByRole('link', { name: tr('common.login.continueGoogle') }),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument()
  })
})

describe('Language dropdown on the sign-in screen', () => {
  afterEach(() => {
    localStorage.clear()
  })

  it('sits below the sign-in options', async () => {
    renderAt('/login')

    const lastOption = await screen.findByRole('link', { name: tr('common.login.continueGitHub') })
    const dropdown = screen.getByRole('button', {
      name: tr('common.languageMenu.current', { code: 'KO', language: '한국어' }),
    })
    expect(lastOption.compareDocumentPosition(dropdown)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })

  it('switches to Korean and keeps it under the key the app reads after sign-in', async () => {
    await i18n.changeLanguage('en')
    const user = userEvent.setup()
    renderAt('/login')

    await user.click(screen.getByRole('button', { name: 'Language EN (English)' }))
    await user.click(screen.getByRole('menuitemradio', { name: '한국어' }))

    expect(localStorage.getItem('studio-language')).toBe('ko')
    expect(screen.getByRole('button', { name: '언어 KO (한국어)' })).toBeInTheDocument()
  })
})
