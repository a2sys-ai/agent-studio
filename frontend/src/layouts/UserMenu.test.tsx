import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { createQueryClient } from '@/app/queryClient'
import i18n from '@/i18n'
import { SIGNED_IN_ME } from '@/test/setup'

import { UserMenu } from './UserMenu'
import { tr } from '@/test/tr'

function Where() {
  const location = useLocation()
  const from = (location.state as { from?: string } | null)?.from
  return <div data-testid="where">{from ? `${location.pathname}|${from}` : location.pathname}</div>
}

function stubMe(me: Record<string, unknown>, health?: Record<string, unknown>) {
  const logout = vi.fn(async () => new Response(null, { status: 204 }))
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      if (url.includes('/api/auth/logout')) return logout()
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(me), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (health && url.includes('/healthz')) {
        return new Response(JSON.stringify({ status: 'ok', env: 'production', ...health }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      throw new Error(`stub 되지 않은 요청: ${url} ${init?.method ?? ''}`)
    }),
  )
  return logout
}

function renderMenu(onOpenChange = vi.fn(), path = '/', narrow = false) {
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider
        router={createMemoryRouter(
          [
            {
              path: '*',
              element: (
                <>
                  <UserMenu open onOpenChange={onOpenChange} narrow={narrow} />
                  <Where />
                </>
              ),
            },
          ],
          { initialEntries: [path] },
        )}
      />
    </QueryClientProvider>,
  )
  return onOpenChange
}

beforeEach(() => {
  vi.unstubAllGlobals()
})

const menuItems = () => screen.getAllByRole('menuitem').map((item) => item.textContent?.trim())

/** What /healthz reports by default: the bug report form with the version. */
const FORM_URL =
  'https://github.com/a2sys-ai/agent-studio/issues/new?template=bug_report.yml&version=0.1.0'

describe('UserMenu', () => {
  it('이니셜과 title 을 보이고 열면 이름, 이메일, Settings 와 Sign out 항목이 있다', async () => {
    stubMe(SIGNED_IN_ME)
    renderMenu()
    const trigger = await screen.findByTitle('user@example.com')
    expect(trigger).toHaveTextContent('U')
    expect(await screen.findByText('User', { selector: 'p, div, span' })).toBeInTheDocument()
    expect(screen.getAllByText('user@example.com').length).toBeGreaterThan(0)
    expect(menuItems()).toEqual(['Settings', tr('common.userMenu.userGuide'), 'Sign out'])
    expect(screen.queryByRole('button', { name: /Settings/ })).toBeNull()
  })

  it('lists Settings, Users, a divider, User guide, a divider and Sign out for an admin', async () => {
    stubMe({ ...SIGNED_IN_ME, role: 'admin' })
    renderMenu()
    await screen.findByRole('menuitem', { name: 'Users' })
    const rows = Array.from(
      screen.getByRole('menu').querySelectorAll('[role="menuitem"], [role="separator"]'),
    ).map((el) => (el.getAttribute('role') === 'separator' ? '---' : el.textContent?.trim()))
    expect(rows).toEqual([
      'Settings',
      'Users',
      '---',
      tr('common.userMenu.userGuide'),
      '---',
      'Sign out',
    ])
    for (const item of screen.getAllByRole('menuitem')) {
      expect(item).toHaveAttribute('data-slot', 'dropdown-menu-item')
    }
    for (const separator of screen.getAllByRole('separator')) {
      expect(separator).toHaveAttribute('data-slot', 'dropdown-menu-separator')
    }
  })

  it.each([
    ['admin', true],
    ['owner', true],
    ['member', false],
    ['viewer', false],
  ])('역할 %s 에게 Users 항목이 있는가: %s', async (role, shown) => {
    stubMe({ ...SIGNED_IN_ME, role })
    renderMenu()
    await screen.findByRole('menuitem', { name: 'Settings' })
    expect(screen.queryAllByRole('menuitem', { name: 'Users' })).toHaveLength(shown ? 1 : 0)
  })

  it.each([
    ['admin', 'admin'],
    ['owner', 'admin'],
    ['member', 'member'],
    ['viewer', 'viewer'],
  ])('역할 %s 는 %s 로 보인다', async (role, shown) => {
    stubMe({ ...SIGNED_IN_ME, role })
    renderMenu()
    expect(await screen.findByText(shown)).toBeInTheDocument()
  })

  it('shows the demo notice and viewer, and no Sign out or divider before it, in demo', async () => {
    stubMe({ ...SIGNED_IN_ME, role: 'viewer', demo: true })
    renderMenu()
    expect(await screen.findByText(tr('common.userMenu.demo'))).toBeInTheDocument()
    expect(screen.getByText('viewer')).toBeInTheDocument()
    expect(menuItems()).toEqual(['Settings', tr('common.userMenu.userGuide')])
    expect(screen.getAllByRole('separator')).toHaveLength(1)
  })

  it.each([
    ['Settings', '/settings'],
    ['Users', '/users'],
  ])('%s 는 %s 로 가고 메뉴를 닫는다', async (name, path) => {
    const user = userEvent.setup()
    stubMe({ ...SIGNED_IN_ME, role: 'admin' })
    const onOpenChange = renderMenu()
    await user.click(await screen.findByRole('menuitem', { name }))
    expect(screen.getByTestId('where')).toHaveTextContent(path)
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('바깥을 누르면 메뉴를 닫는다', async () => {
    // A modal menu sets pointer-events: none on body while open, yet outside presses still land.
    const user = userEvent.setup({ pointerEventsCheck: 0 })
    stubMe(SIGNED_IN_ME)
    const onOpenChange = renderMenu()
    await screen.findByRole('menuitem', { name: 'Settings' })
    await user.click(screen.getByTestId('where'))
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('test_picture_url_renders_img', async () => {
    stubMe({ ...SIGNED_IN_ME, picture_url: 'https://example.com/me.png' })
    renderMenu()
    const trigger = await screen.findByTitle('user@example.com')
    await waitFor(() =>
      expect(trigger.querySelector('img')).toHaveAttribute('src', 'https://example.com/me.png'),
    )
  })

  it('test_sign_out_calls_logout', async () => {
    const user = userEvent.setup()
    const logout = stubMe(SIGNED_IN_ME)
    renderMenu()
    await user.click(await screen.findByRole('menuitem', { name: 'Sign out' }))
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1))
  })

  it('opens the guide in a new tab from User guide and leaves the open screen as it is', async () => {
    const user = userEvent.setup()
    stubMe(SIGNED_IN_ME)
    const onOpenChange = renderMenu(vi.fn(), '/experiments?x=1')
    const guide = await screen.findByRole('menuitem', { name: tr('common.userMenu.userGuide') })
    expect(guide).toHaveAttribute('href', '/guide')
    expect(guide).toHaveAttribute('target', '_blank')
    expect(guide).toHaveAttribute('rel', 'noreferrer')
    // The book icon is its only icon: no arrow after the name.
    expect(guide.querySelectorAll('svg')).toHaveLength(1)
    expect(guide.querySelector('svg.lucide-book-open')).not.toBeNull()

    await user.click(guide)
    expect(screen.getByTestId('where')).toHaveTextContent('/experiments')
    expect(screen.getByTestId('where')).not.toHaveTextContent('/guide')
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('puts Report an issue under User guide and opens the address /healthz names as it is', async () => {
    stubMe({ ...SIGNED_IN_ME, role: 'admin' }, { version: '0.1.0', issue_report_url: FORM_URL })
    renderMenu()
    const report = await screen.findByRole('menuitem', { name: tr('common.userMenu.reportIssue') })
    expect(menuItems()).toEqual([
      'Settings',
      'Users',
      tr('common.userMenu.userGuide'),
      tr('common.userMenu.reportIssue'),
      'Sign out',
    ])

    expect(report).toHaveAttribute('href', FORM_URL)
    // It leaves the app in a new tab. The bug icon is its only icon: no arrow after the name.
    expect(report).toHaveAttribute('target', '_blank')
    expect(report.querySelectorAll('svg')).toHaveLength(1)
    expect(report.querySelector('svg.lucide-bug')).not.toBeNull()
  })

  it('names both entries in English when the screen is in English', async () => {
    await i18n.changeLanguage('en')
    stubMe(SIGNED_IN_ME, { version: '0.1.0', issue_report_url: FORM_URL })
    renderMenu()
    await screen.findByRole('menuitem', { name: 'Report an issue' })
    expect(menuItems()).toEqual(['Settings', 'User guide', 'Report an issue', 'Sign out'])
  })

  it('opens another address when the install names its own', async () => {
    stubMe(SIGNED_IN_ME, {
      version: '0.1.0',
      issue_report_url: 'https://support.example.com/new?team=studio',
    })
    renderMenu()
    expect(
      await screen.findByRole('menuitem', { name: tr('common.userMenu.reportIssue') }),
    ).toHaveAttribute('href', 'https://support.example.com/new?team=studio')
  })

  it('has no Report an issue when the address is empty', async () => {
    stubMe(SIGNED_IN_ME, { version: '0.1.0', issue_report_url: '' })
    renderMenu()
    await screen.findByRole('menuitem', { name: tr('common.userMenu.userGuide') })
    const asked = () =>
      vi.mocked(globalThis.fetch).mock.results.filter((result) => result.type === 'return')
    // /api/auth/me and /healthz have both answered.
    await waitFor(() => expect(asked()).toHaveLength(2))
    await Promise.all(asked().map((result) => result.value))
    await new Promise((resolve) => setTimeout(resolve, 50))

    expect(screen.queryByRole('menuitem', { name: tr('common.userMenu.reportIssue') })).toBeNull()
  })

  it('has no Report an issue when the server status cannot be read', async () => {
    stubMe(SIGNED_IN_ME)
    renderMenu()
    await screen.findByRole('menuitem', { name: tr('common.userMenu.userGuide') })
    expect(screen.queryByRole('menuitem', { name: tr('common.userMenu.reportIssue') })).toBeNull()
  })

  describe('on a narrow screen', () => {
    const rows = () =>
      Array.from(
        screen.getByRole('menu').querySelectorAll('[role="menuitem"], [role="separator"]'),
      ).map((el) => (el.getAttribute('role') === 'separator' ? '---' : el.textContent?.trim()))

    it('adds Dark mode and Language between the two entries and Sign out', async () => {
      stubMe({ ...SIGNED_IN_ME, role: 'admin' }, { version: '0.1.0', issue_report_url: FORM_URL })
      renderMenu(vi.fn(), '/', true)
      await screen.findByRole('menuitem', { name: tr('common.userMenu.reportIssue') })
      expect(rows()).toEqual([
        'Settings',
        'Users',
        '---',
        tr('common.userMenu.userGuide'),
        tr('common.userMenu.reportIssue'),
        '---',
        'Dark mode',
        '언어KO',
        '---',
        'Sign out',
      ])
    })

    it('switches the theme from Dark mode', async () => {
      const user = userEvent.setup()
      localStorage.setItem('studio-theme', 'light')
      stubMe(SIGNED_IN_ME)
      renderMenu(vi.fn(), '/', true)
      await user.click(await screen.findByRole('menuitem', { name: 'Dark mode' }))
      expect(localStorage.getItem('studio-theme')).toBe('dark')
      // Back, so later tests start light.
      await user.click(await screen.findByRole('menuitem', { name: 'Light mode' }))
      expect(localStorage.getItem('studio-theme')).toBe('light')
    })

    it('changes the language from Language', async () => {
      const user = userEvent.setup()
      stubMe(SIGNED_IN_ME)
      renderMenu(vi.fn(), '/', true)
      expect(screen.queryByRole('menuitemradio')).toBeNull()
      // The choice opens inside the same menu, which stays open.
      await user.click(await screen.findByRole('menuitem', { name: /언어/ }))
      expect(screen.getByRole('menuitem', { name: /언어/ })).toHaveAttribute(
        'aria-expanded',
        'true',
      )
      expect(screen.getByRole('menuitemradio', { name: '한국어' })).toBeChecked()
      await user.click(screen.getByRole('menuitemradio', { name: 'English' }))
      await waitFor(() => expect(i18n.resolvedLanguage).toBe('en'))
    })
  })
})
