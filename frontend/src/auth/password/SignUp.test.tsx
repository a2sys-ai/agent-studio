import { onlineManager, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import i18n from '@/i18n'
import { LoginPage } from '@/routes/LoginPage'
import { SignUpPage } from '@/routes/SignUpPage'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { tr, trPattern } from '@/test/tr'

const PROFILE = {
  email: 'new@example.com',
  name: 'New Person',
  picture_url: null,
  role: 'member',
  demo: false,
  signed_in_with: 'password',
}

function renderAt(path: string) {
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/signup" element={<SignUpPage />} />
          <Route path="/" element={<p>Home screen</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

/** Answers the methods request and hands every POST to `post`. */
function stubServer(signupMethods: string[], post?: (request: Request) => Response) {
  const posts: Request[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(input, init)
      if (request.url.includes('/api/auth/methods')) {
        return json({ methods: ['password'], signup_methods: signupMethods })
      }
      if (request.method === 'POST' && post) {
        posts.push(request.clone())
        return post(request)
      }
      throw new Error(`unstubbed request: ${request.url}`)
    }),
  )
  return posts
}

async function fillAndSubmit(password = 'a new passphrase') {
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText(tr('common.signUpForm.name')), 'New Person')
  await user.type(screen.getByLabelText(tr('common.signUpForm.email')), 'new@example.com')
  await user.type(screen.getByLabelText(tr('common.signUpForm.password')), password)
  await user.click(screen.getByRole('button', { name: tr('common.signUpForm.submit') }))
}

beforeEach(async () => {
  await i18n.changeLanguage('en')
})

// The language dropdown tests store the pick; later tests start without it.
afterEach(() => {
  localStorage.clear()
})

describe('Sign-up link on the sign-in screen', () => {
  it('links to the sign-up screen when the server takes password sign-ups', async () => {
    stubServer(['password'])

    renderAt('/login')

    expect(await screen.findByRole('link', { name: tr('common.login.signUp') })).toHaveAttribute(
      'href',
      '/signup',
    )
    expect(screen.getByText(/No account yet\?/)).toBeInTheDocument()
  })

  it('has no sign-up link when sign-up is turned off', async () => {
    stubServer([])

    renderAt('/login')

    expect(await screen.findByLabelText(tr('common.signUpForm.email'))).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: tr('common.login.signUp') })).not.toBeInTheDocument()
  })
})

describe('SignUpPage', () => {
  it('creates the account, signs in and opens the app', async () => {
    const posts = stubServer(['password'], () => json(PROFILE, 201))

    renderAt('/signup')
    await fillAndSubmit()

    expect(await screen.findByText('Home screen')).toBeInTheDocument()
    expect(posts[0].url).toContain('/api/auth/password/signup')
    expect(await posts[0].json()).toEqual({
      name: 'New Person',
      email: 'new@example.com',
      password: 'a new passphrase',
    })
  })

  it('shows the same refusal for any email that cannot be used', async () => {
    stubServer(['password'], () =>
      json({ code: 'conflict', message: 'refused', request_id: 'r1' }, 409),
    )

    renderAt('/signup')
    await fillAndSubmit()

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.apiError.signUpRefused'))
  })

  it('puts the password rule under the password after a 422 on that field', async () => {
    stubServer(['password'], () =>
      json(
        {
          code: 'validation_failed',
          message: 'Use a password of at least 12 characters.',
          detail: [{ loc: ['body', 'password'], msg: 'x', type: 'value_error' }],
          request_id: 'r1',
        },
        422,
      ),
    )

    renderAt('/signup')
    await fillAndSubmit('short password')

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.signUpForm.passwordRule'))
    expect(screen.getByLabelText(tr('common.signUpForm.password'))).toHaveAttribute(
      'aria-invalid',
      'true',
    )
  })

  it('says sign-up is closed and offers sign-in when the server takes no sign-ups', async () => {
    stubServer([])

    renderAt('/signup')

    expect(await screen.findByText(trPattern('common.signUp.closed'))).toBeInTheDocument()
    expect(screen.queryByLabelText(tr('common.signUpForm.password'))).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: tr('common.signUp.signIn') })).toHaveAttribute(
      'href',
      '/login',
    )
  })

  it('asks for the options again after a 404 and says sign-up is closed', async () => {
    let signupMethods = ['password']
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const request = input instanceof Request ? input : new Request(input, init)
        if (request.url.includes('/api/auth/methods')) {
          return json({ methods: ['password'], signup_methods: signupMethods })
        }
        signupMethods = []
        return json({ code: 'not_found', message: 'off', request_id: 'r1' }, 404)
      }),
    )

    renderAt('/signup')
    await fillAndSubmit()

    expect(await screen.findByText(trPattern('common.signUp.closed'))).toBeInTheDocument()
    expect(screen.queryByLabelText(tr('common.signUpForm.password'))).not.toBeInTheDocument()
  })

  it('keeps the form and shows a server error for a 404 while sign-up is still on', async () => {
    stubServer(['password'], () => new Response('<html>Not Found</html>', { status: 404 }))

    renderAt('/signup')
    await fillAndSubmit()

    expect(await screen.findByRole('alert')).toHaveTextContent(/server error/)
    expect(screen.getByLabelText(tr('common.signUpForm.password'))).toBeInTheDocument()
  })

  it('draws nothing until the sign-up options arrive', async () => {
    let answer: (response: Response) => void = () => {}
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => (answer = resolve)))
    vi.stubGlobal('fetch', fetchMock)

    renderAt('/signup')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled())

    expect(screen.queryByRole('heading')).not.toBeInTheDocument()
    expect(screen.queryByLabelText(tr('common.signUpForm.password'))).not.toBeInTheDocument()
    answer(json({ methods: ['password'], signup_methods: [] }))
    expect(
      await screen.findByRole('heading', { name: tr('common.signUp.closedTitle') }),
    ).toBeInTheDocument()
  })

  it('offers the language dropdown while the sign-up options are still loading', async () => {
    let answer: (response: Response) => void = () => {}
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => (answer = resolve)))
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()

    renderAt('/signup')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled())

    await user.click(
      screen.getByRole('button', {
        name: tr('common.languageMenu.current', { code: 'EN', language: 'English' }),
      }),
    )
    await user.click(screen.getByRole('menuitemradio', { name: '한국어' }))
    expect(screen.getByRole('button', { name: '언어 KO (한국어)' })).toBeInTheDocument()
    expect(screen.queryByRole('heading')).not.toBeInTheDocument()

    answer(json({ methods: ['password'], signup_methods: ['password'] }))
    expect(await screen.findByLabelText('이름')).toBeInTheDocument()
  })

  it('says the options could not load while the browser is offline', async () => {
    onlineManager.setOnline(false)
    vi.stubGlobal('fetch', vi.fn())

    try {
      renderAt('/signup')

      expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.signUp.loadFailed'))
      expect(screen.getByRole('link', { name: tr('common.signUp.signIn') })).toHaveAttribute(
        'href',
        '/login',
      )
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it('offers Try again when the options fail to load', async () => {
    let fail = true
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        fail
          ? json({ code: 'internal', message: 'x', request_id: 'r1' }, 500)
          : json({ methods: ['password'], signup_methods: ['password'] }),
      ),
    )

    renderAt('/signup')
    const retry = await screen.findByRole('button', { name: tr('common.signUp.retry') })
    fail = false
    await userEvent.setup().click(retry)

    expect(await screen.findByLabelText(tr('common.signUpForm.password'))).toBeInTheDocument()
  })

  it('names the broken password rule', async () => {
    stubServer(['password'], () =>
      json(
        {
          code: 'validation_failed',
          message: 'x',
          detail: [{ loc: ['body', 'password'], msg: 'x', type: 'value_error' }],
          request_id: 'r1',
        },
        422,
      ),
    )

    renderAt('/signup')
    await fillAndSubmit('new@example.com')

    expect(await screen.findByRole('alert')).toHaveTextContent(
      tr('common.signUpForm.passwordIsEmail'),
    )
  })

  it('counts an emoji as one character when naming a short password', async () => {
    stubServer(['password'], () =>
      json(
        {
          code: 'validation_failed',
          message: 'x',
          detail: [{ loc: ['body', 'password'], msg: 'x', type: 'value_error' }],
          request_id: 'r1',
        },
        422,
      ),
    )

    renderAt('/signup')
    await fillAndSubmit('abcdefghij😀')

    expect(await screen.findByRole('alert')).toHaveTextContent(
      tr('common.signUpForm.passwordTooShort'),
    )
  })

  it('drops the password message once the email changes', async () => {
    stubServer(['password'], () =>
      json(
        {
          code: 'validation_failed',
          message: 'x',
          detail: [{ loc: ['body', 'password'], msg: 'x', type: 'value_error' }],
          request_id: 'r1',
        },
        422,
      ),
    )

    renderAt('/signup')
    await fillAndSubmit('new@example.com')
    await screen.findByRole('alert')
    await userEvent.setup().type(screen.getByLabelText(tr('common.signUpForm.email')), 'x')

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('names the allowed domain when the email is outside it', async () => {
    stubServer(['password'], () =>
      json(
        {
          code: 'validation_failed',
          message: 'x',
          detail: [
            {
              loc: ['body', 'email'],
              msg: 'x',
              type: 'email_domain',
              ctx: { domain: 'example.com' },
            },
          ],
          request_id: 'r1',
        },
        422,
      ),
    )

    renderAt('/signup')
    await fillAndSubmit()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      tr('common.signUpForm.emailDomain', { domain: 'example.com' }),
    )
    expect(screen.getByLabelText(tr('common.signUpForm.email'))).toHaveAttribute(
      'aria-invalid',
      'true',
    )
  })

  it('links Sign in in the refusal and shows progress while it waits', async () => {
    let answer: (response: Response) => void = () => {}
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const request = input instanceof Request ? input : new Request(input, init)
        if (request.url.includes('/api/auth/methods')) {
          return json({ methods: ['password'], signup_methods: ['password'] })
        }
        return new Promise<Response>((resolve) => (answer = resolve))
      }),
    )

    renderAt('/signup')
    await fillAndSubmit()

    expect(screen.getByRole('button', { name: tr('common.signUpForm.submitting') })).toBeDisabled()
    expect(screen.getByLabelText(tr('common.signUpForm.email'))).toBeDisabled()
    answer(json({ code: 'conflict', message: 'refused', request_id: 'r1' }, 409))
    const alert = await screen.findByRole('alert')
    expect(
      within(alert).getByRole('link', {
        name: tr('common.signUpForm.refused').match(/<signIn>(.*)<\/signIn>/)![1],
      }),
    ).toHaveAttribute('href', '/login')
  })

  it('shows the same language dropdown as the sign-in screen below the form', async () => {
    stubServer(['password'])

    renderAt('/signup')

    const submit = await screen.findByRole('button', { name: tr('common.signUpForm.submit') })
    const dropdown = screen.getByRole('button', {
      name: tr('common.languageMenu.current', { code: 'EN', language: 'English' }),
    })
    expect(submit.compareDocumentPosition(dropdown)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)

    await userEvent.setup().click(dropdown)
    expect(screen.getByRole('menuitemradio', { name: 'English' })).toBeChecked()
    expect(screen.getByRole('menuitemradio', { name: '한국어' })).not.toBeChecked()
  })

  it('shows the refusal in Korean when the language is Korean', async () => {
    await i18n.changeLanguage('ko')
    stubServer(['password'], () =>
      json({ code: 'conflict', message: 'refused', request_id: 'r1' }, 409),
    )

    renderAt('/signup')
    const user = userEvent.setup()
    await user.type(await screen.findByLabelText('이름'), 'New Person')
    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login')
    await user.type(screen.getByLabelText('이메일'), 'new@example.com')
    await user.type(screen.getByLabelText('비밀번호'), 'a new passphrase')
    await user.click(screen.getByRole('button', { name: 'Sign up' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      '해당 정보로는 계정을 생성할 수 없습니다.',
    )
  })
})
