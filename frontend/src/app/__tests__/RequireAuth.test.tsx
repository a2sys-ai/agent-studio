import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import { createQueryClient } from '@/app/queryClient'
import { appRoutes } from '@/app/router'
import { tr } from '@/test/tr'

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

/** Return to the signed-out state, overriding setup's default stub. */
function signedOut() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      // Before the /api/auth/me check: that prefix also matches /api/auth/methods.
      if (url.includes('/api/auth/methods')) return json({ methods: ['google', 'github'] })
      if (url.includes('/api/auth/me')) {
        return json({ code: 'unauthorized', message: 'Sign-in required.', request_id: 'r' }, 401)
      }
      throw new Error(`stub 되지 않은 요청: ${url}`)
    }),
  )
}

function renderAt(path: string) {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter(appRoutes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  )
}

describe('로그인 가드', () => {
  it('미로그인이면 보호된 화면 대신 로그인 화면이 뜬다', async () => {
    signedOut()

    renderAt('/experiments')

    expect(
      await screen.findByRole('heading', { name: tr('common.login.title') }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Experiments' })).not.toBeInTheDocument()
  })

  it('로그인했으면 그대로 통과한다', async () => {
    renderAt('/experiments')

    expect(await screen.findByRole('heading', { name: 'Experiments' })).toBeInTheDocument()
  })

  it('로그인 화면은 서버 경로로 나가는 링크를 준다', async () => {
    signedOut()

    renderAt('/login')

    // A react-router link does not do; OAuth needs a real browser navigation.
    expect(await screen.findByRole('link', { name: /Google/ })).toHaveAttribute(
      'href',
      '/api/auth/login',
    )
  })

  it('로그인한 사용자는 사용자 메뉴에서 자기 계정과 로그아웃을 본다', async () => {
    renderAt('/experiments')
    await userEvent.click(await screen.findByTitle('user@example.com'))

    expect(await screen.findByText('user@example.com')).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'Sign out' })).toBeInTheDocument()
  })

  it('로그아웃을 누르면 서버에 알리고 로그인 화면으로 간다', async () => {
    renderAt('/experiments')
    await userEvent.click(await screen.findByTitle('user@example.com'))

    await userEvent.click(await screen.findByRole('menuitem', { name: 'Sign out' }))

    expect(
      await screen.findByRole('heading', { name: tr('common.login.title') }),
    ).toBeInTheDocument()
    const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map(([input]) =>
      typeof input === 'string' ? input : (input as Request).url,
    )
    expect(calls.some((url: string) => url.includes('/api/auth/logout'))).toBe(true)
  })
})

describe('demo 화면', () => {
  it('demo 사용자는 로그아웃 버튼을 보지 않는다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
        if (url.includes('/api/auth/me')) {
          return json({
            email: 'demo@example.com',
            name: 'Demo',
            picture_url: null,
            role: 'viewer',
            demo: true,
          })
        }
        throw new Error(`stub 되지 않은 요청: ${url}`)
      }),
    )

    renderAt('/experiments')

    await userEvent.click(await screen.findByTitle('demo@example.com'))

    expect(await screen.findByText(/데모 — 로그인 없이 보이는 화면/)).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: 'Sign out' })).not.toBeInTheDocument()
  })
})

describe('가드가 오류와 미로그인을 구분한다', () => {
  function failing(status: number) {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
        if (url.includes('/api/auth/me')) {
          return json({ code: 'internal_error', message: 'x', request_id: 'r' }, status)
        }
        throw new Error(`stub 되지 않은 요청: ${url}`)
      }),
    )
  }

  it('서버 오류는 로그인 화면이 아니라 오류를 보여 준다', async () => {
    failing(500)

    renderAt('/experiments')

    // Reading 500 as signed out would bring the user back to this screen even after signing in.
    expect(await screen.findByRole('heading', { name: '오류 500' })).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: tr('common.login.title') }),
    ).not.toBeInTheDocument()
  })

  it('네트워크가 끊겨도 로그인 화면으로 보내지 않는다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }),
    )

    renderAt('/experiments')

    expect(
      await screen.findByRole('heading', { name: tr('common.routeError.renderFailed') }),
    ).toBeInTheDocument()
  })
})

describe('로그인 화면의 실패 사유', () => {
  it('서버가 붙인 error 를 사람이 읽을 문구로 보여 준다', async () => {
    signedOut()

    renderAt('/login?error=not_allowed')

    expect(await screen.findByRole('alert')).toHaveTextContent(/허용된 Google 또는 GitHub 계정/)
  })

  it('모르는 error 값은 일반 문구로 떨어뜨린다', async () => {
    signedOut()

    renderAt('/login?error=made-up')

    expect(await screen.findByRole('alert')).toHaveTextContent(/올바르지 않습니다/)
  })
})
