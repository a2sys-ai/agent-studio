import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import { SIGNED_IN_ME } from '@/test/setup'

import { createQueryClient } from './queryClient'
import { appRoutes, PAGES } from './router'
import { buildNav, SCREENS } from './screens'
import { tr } from '@/test/tr'

function json(body: unknown) {
  return new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })
}

function renderAt(path: string) {
  const router = createMemoryRouter(appRoutes, { initialEntries: [path] })
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
}

describe('public application shell', () => {
  it('registers only the migrated screens', () => {
    expect(SCREENS.map((s) => s.path)).toEqual([
      '/experiments',
      '/experiments/:experimentId',
      '/experiments/:experimentId/compare',
      '/experiments/:experimentId/history',
      '/experiments/:experimentId/access',
      '/experiments/:experimentId/agents/:agentId',
      '/experiments/:experimentId/runs/:variantId',
      '/experiments/:experimentId/runs/:variantId/repeats/:runId',
      '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task',
      '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task/trace',
      '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task/runlog',
      '/experiments/:experimentId/runs/:variantId/repeats/:runId/problems/:task/files',
      '/experiments/:experimentId/forks/:runId',
      '/experiments/:experimentId/forks/:runId/trace',
      '/runs/:runId',
      '/runs/:runId/problems/:instanceId',
      '/datasets',
      '/users',
      '/settings',
      '/guide',
    ])
    expect(SCREENS.every((s) => s.path in PAGES)).toBe(true)
    // User Settings opens from the user menu, so only Experiments and Datasets are in the sidebar.
    expect(buildNav().map((section) => section.screens.map((s) => s.path))).toEqual([
      ['/experiments', '/datasets'],
    ])
  })

  it('renders the shell and fallback without requesting feature APIs', async () => {
    renderAt('/missing')
    expect(await screen.findByText('Page Not Found')).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: tr('common.appLayout.mainMenu') })
    // The public build names the sidebar group GYM (#1740).
    expect(within(nav).getByText('GYM')).toBeInTheDocument()
    expect(nav).toHaveTextContent('Experiments')
    expect(nav).toHaveTextContent('Datasets')
    expect(nav).not.toHaveTextContent('User Settings')
    expect(screen.getByRole('link', { name: 'Agent Studio' })).toHaveAttribute(
      'href',
      '/experiments',
    )
  })

  it('opens User Settings at /settings with its two cards in order', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(input instanceof Request ? input.url : String(input), 'http://test')
        if (url.pathname === '/api/auth/me') return json({ ...SIGNED_IN_ME, role: 'admin' })
        if (url.pathname === '/api/me/api-keys') return json([])
        if (url.pathname === '/api/me/api-tokens') return json([])
        throw new Error(`unstubbed request: ${url.pathname}`)
      }),
    )
    renderAt('/settings')
    expect(await screen.findByRole('heading', { level: 1, name: 'User Settings' })).toBeVisible()
    await screen.findByRole('heading', { level: 2, name: 'Studio API Tokens' })
    expect(screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent)).toEqual([
      'API Keys',
      'Studio API Tokens',
    ])
  })

  it('opens User Settings from the user menu and closes the menu', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(input instanceof Request ? input.url : String(input), 'http://test')
        if (url.pathname === '/api/auth/me') return json(SIGNED_IN_ME)
        if (url.pathname === '/api/me/api-keys') return json([])
        if (url.pathname === '/api/me/api-tokens') return json([])
        throw new Error(`unstubbed request: ${url.pathname}`)
      }),
    )
    renderAt('/missing')
    const trigger = await screen.findByTitle(SIGNED_IN_ME.email)
    await userEvent.click(trigger)
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Settings' }))

    expect(await screen.findByRole('heading', { level: 1, name: 'User Settings' })).toBeVisible()
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
  })
})
