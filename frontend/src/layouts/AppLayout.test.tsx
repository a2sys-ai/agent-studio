import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createQueryClient } from '@/app/queryClient'
import { appRoutes } from '@/app/router'
import { json } from '@/test/agents'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr } from '@/test/tr'

function setNarrow(narrow: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn((query: string) => ({
      matches: narrow,
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  )
}

// The guard takes a tick to check /api/auth/me, so wait for it.
async function renderApp(path = '/settings', { narrow = true } = {}) {
  setNarrow(narrow)
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter(appRoutes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  )
  return await screen.findByRole('button', { name: narrow ? 'Open menu' : 'Collapse sidebar' })
}

/**
 * On narrow screens the sidebar becomes a drawer. jsdom does not apply media queries, so only the
 * open state is checked.
 */
beforeEach(() => {
  localStorage.clear()
})

afterEach(() => vi.unstubAllGlobals())

describe('AppLayout 서랍', () => {
  it('처음에는 닫혀 있다', async () => {
    const hamburger = await renderApp()

    expect(hamburger).toHaveAttribute('aria-expanded', 'false')
    expect(document.querySelector('[data-slot="drawer-backdrop"]')).toBeNull()
  })

  it('햄버거로 열고 바깥을 눌러 닫는다', async () => {
    const hamburger = await renderApp()

    await userEvent.click(hamburger)
    expect(hamburger).toHaveAttribute('aria-expanded', 'true')

    await userEvent.click(document.querySelector('[data-slot="drawer-backdrop"]')!)
    expect(hamburger).toHaveAttribute('aria-expanded', 'false')
  })

  it('Escape 로 닫는다', async () => {
    const hamburger = await renderApp()
    await userEvent.click(hamburger)

    await userEvent.keyboard('{Escape}')

    expect(hamburger).toHaveAttribute('aria-expanded', 'false')
  })

  it('닫힌 서랍 안으로는 키보드 초점이 들어가지 않는다', async () => {
    const hamburger = await renderApp()
    const sidebar = document.getElementById('app-sidebar')!
    expect(sidebar).toHaveAttribute('inert')

    await userEvent.click(hamburger)
    expect(sidebar).not.toHaveAttribute('inert')

    await userEvent.keyboard('{Escape}')
    expect(sidebar).toHaveAttribute('inert')
  })

  it('넓은 화면의 사이드바는 막지 않는다', async () => {
    const toggle = await renderApp('/settings', { narrow: false })
    const sidebar = document.getElementById('app-sidebar')!
    expect(sidebar).not.toHaveAttribute('inert')

    await userEvent.click(toggle)
    expect(sidebar).not.toHaveAttribute('inert')
  })

  it('서랍 안에 초점을 두고 Escape 로 닫으면 햄버거로 돌아온다', async () => {
    const hamburger = await renderApp()
    await userEvent.click(hamburger)
    const sidebar = document.getElementById('app-sidebar')!
    within(sidebar).getByRole('link', { name: 'Datasets' }).focus()

    await userEvent.keyboard('{Escape}')

    expect(hamburger).toHaveFocus()
  })

  it('메뉴를 골라 닫히면 초점이 숨은 서랍에 남지 않는다', async () => {
    const hamburger = await renderApp()
    await userEvent.click(hamburger)

    const nav = screen.getByRole('navigation', { name: tr('common.appLayout.mainMenu') })
    await userEvent.click(within(nav).getByRole('link', { name: 'Datasets' }))

    expect(await screen.findByRole('heading', { name: 'Datasets' })).toBeInTheDocument()
    expect(hamburger).toHaveFocus()
  })

  it('바깥을 눌러 닫으면 초점이 숨은 서랍에 남지 않는다', async () => {
    const hamburger = await renderApp()
    await userEvent.click(hamburger)
    const sidebar = document.getElementById('app-sidebar')!
    within(sidebar).getByRole('link', { name: 'Datasets' }).focus()

    await userEvent.click(document.querySelector('[data-slot="drawer-backdrop"]')!)

    expect(hamburger).toHaveAttribute('aria-expanded', 'false')
    expect(sidebar).not.toContainElement(document.activeElement as HTMLElement)
  })
})

describe('가이드 진입점', () => {
  it('is in the user menu, not in the drawer', async () => {
    const hamburger = await renderApp()
    await userEvent.click(hamburger)
    const sidebar = document.getElementById('app-sidebar')!
    expect(
      within(sidebar).queryByRole('link', { name: tr('common.userMenu.userGuide') }),
    ).toBeNull()
    await userEvent.keyboard('{Escape}')

    await userEvent.click(screen.getByTitle(SIGNED_IN_ME.email))
    expect(
      await screen.findByRole('menuitem', { name: tr('common.userMenu.userGuide') }),
    ).toHaveAttribute('href', '/guide')
  })

  it('nav 그룹에는 들어가지 않는다', async () => {
    await renderApp()
    const nav = screen.getByRole('navigation', { name: tr('common.appLayout.mainMenu') })

    expect(
      within(nav).queryByRole('link', { name: tr('common.userMenu.userGuide') }),
    ).not.toBeInTheDocument()
  })
})

describe('사이드바', () => {
  function signInAs(role: string) {
    const base = globalThis.fetch
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = input instanceof Request ? input.url : String(input)
        if (url.includes('/api/auth/me')) return json({ ...SIGNED_IN_ME, role })
        return base(input, init)
      }),
    )
  }

  it('admin 에게도 사이드바에 Users 와 User Settings 가 없다', async () => {
    signInAs('admin')
    await renderApp('/experiments', { narrow: false })
    // Wait for the user menu's role Tag to become admin, so the sidebar is checked after me loads.
    await userEvent.click(screen.getByTitle(SIGNED_IN_ME.email))
    expect(await screen.findByText('admin')).toBeInTheDocument()
    await userEvent.keyboard('{Escape}')

    const nav = screen.getByRole('navigation', { name: tr('common.appLayout.mainMenu') })
    expect(within(nav).queryByRole('link', { name: 'Users' })).not.toBeInTheDocument()
    expect(within(nav).queryByRole('link', { name: 'User Settings' })).not.toBeInTheDocument()
    expect(within(nav).queryByText('Settings')).not.toBeInTheDocument()
  })

  it('/settings 를 직접 열면 User Settings 가 뜨고 사이드바에 선택된 줄이 없다', async () => {
    await renderApp('/settings', { narrow: false })

    expect(await screen.findByRole('heading', { name: 'User Settings' })).toBeInTheDocument()
    const sidebar = document.getElementById('app-sidebar')!
    expect(sidebar.querySelectorAll('[aria-current="page"]')).toHaveLength(0)
  })

  it('접으면 56px 아이콘 레일이 되고 새로고침해도 남는다', async () => {
    const toggle = await renderApp('/settings', { narrow: false })
    await userEvent.click(toggle)

    const sidebar = document.getElementById('app-sidebar')!
    expect(sidebar).toHaveClass('w-14')
    expect(localStorage.getItem('studio-sidebar')).toBe('collapsed')
  })

  it('저장된 접힘 상태로 시작한다', async () => {
    localStorage.setItem('studio-sidebar', 'collapsed')
    setNarrow(false)
    render(
      <QueryClientProvider client={createQueryClient()}>
        <RouterProvider router={createMemoryRouter(appRoutes, { initialEntries: ['/settings'] })} />
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
  })

  const MADE_BY = { text: 'Copyright © 2026 a2sys', href: 'https://a2sys.ai' }

  it('shows the maker line under the menu of the wide sidebar, linked in a new tab', async () => {
    await renderApp('/experiments', { narrow: false })
    const sidebar = document.getElementById('app-sidebar')!

    expect(sidebar.lastElementChild).toHaveTextContent(MADE_BY.text)
    const link = within(sidebar.lastElementChild as HTMLElement).getByRole('link')
    expect(link).toHaveTextContent(/^a2sys$/)
    expect(link).toHaveAttribute('href', MADE_BY.href)
    expect(link).toHaveAttribute('target', '_blank')
  })

  it('hides the maker line in the collapsed sidebar', async () => {
    const toggle = await renderApp('/experiments', { narrow: false })
    const sidebar = document.getElementById('app-sidebar')!
    expect(sidebar).toHaveTextContent(MADE_BY.text)

    await userEvent.click(toggle)

    expect(sidebar).toHaveClass('w-14')
    expect(sidebar).not.toHaveTextContent(MADE_BY.text)
    expect(sidebar.querySelector('a[target="_blank"]')).toBeNull()
  })

  it('shows the maker line in the drawer on a narrow screen', async () => {
    const hamburger = await renderApp()
    await userEvent.click(hamburger)

    const sidebar = document.getElementById('app-sidebar')!
    expect(sidebar).toHaveTextContent(MADE_BY.text)
  })

  it('keeps only the navigation list in the drawer and puts the rest in the user menu', async () => {
    const hamburger = await renderApp()
    await userEvent.click(hamburger)
    const sidebar = document.getElementById('app-sidebar')!
    expect(within(sidebar).queryAllByRole('button')).toHaveLength(0)
    await userEvent.keyboard('{Escape}')

    await userEvent.click(screen.getByTitle(SIGNED_IN_ME.email))
    expect(await screen.findByRole('menuitem', { name: /(Dark|Light) mode/ })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: /언어/ })).toHaveTextContent('KO')
  })

  it('folds the language choice again when the user menu is reopened', async () => {
    await renderApp()
    await userEvent.click(screen.getByTitle(SIGNED_IN_ME.email))
    await userEvent.click(await screen.findByRole('menuitem', { name: /언어/ }))
    expect(screen.getAllByRole('menuitemradio')).toHaveLength(2)
    await userEvent.keyboard('{Escape}')

    await userEvent.click(screen.getByTitle(SIGNED_IN_ME.email))
    await screen.findByRole('menuitem', { name: /언어/ })
    expect(screen.queryByRole('menuitemradio')).toBeNull()
  })

  it('has no theme or language entry in the user menu on a wide screen', async () => {
    await renderApp('/experiments', { narrow: false })
    await userEvent.click(screen.getByTitle(SIGNED_IN_ME.email))
    await screen.findByRole('menuitem', { name: tr('common.userMenu.userGuide') })

    expect(screen.queryByRole('menuitem', { name: /(Dark|Light) mode/ })).toBeNull()
    expect(screen.queryByRole('menuitem', { name: /언어/ })).toBeNull()
  })
})
