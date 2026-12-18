import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PasswordLogin } from '@/auth/password/PasswordLogin'
import i18n from '@/i18n'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { tr } from '@/test/tr'

function stubLogin(response: () => Response) {
  const calls: unknown[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : new Request(input, init)
      if (!request.url.includes('/api/auth/password/login')) {
        throw new Error(`unstubbed request: ${request.url}`)
      }
      calls.push(await request.json())
      return response()
    }),
  )
  return calls
}

async function signIn(password = 'correct horse battery') {
  const user = userEvent.setup()
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <MemoryRouter initialEntries={['/login']}>
        <Routes>
          <Route path="/login" element={<PasswordLogin />} />
          <Route path="/" element={<p>home screen</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await user.type(screen.getByLabelText('Email'), 'admin@example.com')
  await user.type(screen.getByLabelText('Password'), password)
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
}

const PROFILE = {
  email: 'admin@example.com',
  name: 'admin',
  picture_url: null,
  role: 'admin',
  demo: false,
  signed_in_with: 'password',
}

afterEach(() => vi.unstubAllGlobals())

describe('PasswordLogin', () => {
  it('sends the email and password and goes to the home screen', async () => {
    const calls = stubLogin(() => json(PROFILE))

    await signIn()

    expect(await screen.findByText('home screen')).toBeInTheDocument()
    expect(calls).toEqual([{ email: 'admin@example.com', password: 'correct horse battery' }])
  })

  it('tells the person to wait and ask an administrator after a 429', async () => {
    stubLogin(() => json({ code: 'too_many_attempts', message: 'locked', request_id: 'r1' }, 429))

    await signIn()

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.login.locked'))
  })

  it('says the email or password is incorrect after a 422', async () => {
    stubLogin(() => json({ code: 'validation_failed', message: 'bad', request_id: 'r1' }, 422))

    await signIn('x'.repeat(200))

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.apiError.signInRefused'))
  })

  it('says it was a server error after a 500', async () => {
    stubLogin(() => json({ code: 'internal_error', message: 'boom', request_id: 'r1' }, 500))

    await signIn()

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.login.serverError'))
  })

  it('says the email or password is incorrect after a sign_in_refused 401', async () => {
    stubLogin(() =>
      json(
        { code: 'sign_in_refused', message: 'Email or password is incorrect.', request_id: 'r1' },
        401,
      ),
    )

    await signIn()

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.apiError.signInRefused'))
  })

  it('keeps the English text on the English screen', async () => {
    await i18n.changeLanguage('en')
    stubLogin(() => json({ code: 'too_many_attempts', message: 'locked', request_id: 'r1' }, 429))

    await signIn()

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Too many failed attempts. Try again in 15 minutes, or ask an Admin to reset the password.',
    )
  })

  it('changes a shown error to the language picked after it', async () => {
    stubLogin(() => json({ code: 'sign_in_refused', message: 'x', request_id: 'r1' }, 401))
    await signIn()
    await screen.findByRole('alert')

    await act(() => i18n.changeLanguage('en'))

    expect(screen.getByRole('alert')).toHaveTextContent(
      'The email or password is incorrect. Check them and try again.',
    )
  })

  it('lets the person try again after an error', async () => {
    stubLogin(() => json({ code: 'unauthorized', message: 'no', request_id: 'r1' }, 401))

    await signIn()

    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeEnabled()
  })
})
