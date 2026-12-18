import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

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

afterEach(() => vi.unstubAllGlobals())

describe('LoginPage with password sign-in', () => {
  it('shows the email and password form when the server lists password', async () => {
    stubMethods(() => json({ methods: ['password'] }))

    renderAt('/login')

    expect(await screen.findByLabelText('Email')).toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('says the email or password is incorrect after a 401', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const request = input instanceof Request ? input : new Request(input, init)
        if (request.url.includes('/api/auth/methods')) return json({ methods: ['password'] })
        if (request.method === 'POST') {
          return json(
            {
              code: 'sign_in_refused',
              message: 'Email or password is incorrect.',
              request_id: 'r1',
            },
            401,
          )
        }
        throw new Error(`unstubbed request: ${request.url}`)
      }),
    )
    const user = userEvent.setup()

    renderAt('/login')
    await user.type(await screen.findByLabelText('Email'), 'admin@example.com')
    await user.type(screen.getByLabelText('Password'), 'wrong password!')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(tr('common.apiError.signInRefused'))
  })
})
