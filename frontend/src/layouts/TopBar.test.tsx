import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { type Health, useHealth } from '@/api/queries/health'

import { CrumbsProvider } from './crumbs'
import { TopBar } from './TopBar'
import { tr } from '@/test/tr'

vi.mock('@/api/queries/health', () => ({ useHealth: vi.fn() }))
vi.mock('./UserMenu', () => ({
  UserMenu: ({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) => (
    <button onClick={() => onOpenChange(true)}>{open ? 'user-open' : 'user-closed'}</button>
  ),
}))

const mockHealth = vi.mocked(useHealth)
const health = (data: Partial<Health> | undefined) =>
  mockHealth.mockReturnValue({ data } as ReturnType<typeof useHealth>)

beforeEach(() => {
  health(undefined)
  localStorage.clear()
})

function Where() {
  const l = useLocation()
  const from = (l.state as { from?: string } | null)?.from ?? ''
  return <p data-testid="where">{`${l.pathname}|${from}`}</p>
}

type Props = Partial<Parameters<typeof TopBar>[0]>
function renderBar({
  props = {},
  path = '/experiments?x=1',
}: { props?: Props; path?: string } = {}) {
  const ui = (node: ReactNode) => (
    <MemoryRouter initialEntries={[path]}>
      <CrumbsProvider>
        {node}
        <Where />
      </CrumbsProvider>
    </MemoryRouter>
  )
  return render(
    ui(
      <TopBar
        sidebarOpen
        narrow={false}
        onToggleSidebar={() => {}}
        notifications={<span>bell</span>}
        fallbackCrumb={null}
        {...props}
      />,
    ),
  )
}

describe('env chip', () => {
  it('test_env_label', () => {
    health({ env: 'dev', commit: '08c42b1e9aaaa', version: 'unknown' })
    const { unmount } = renderBar()
    expect(screen.getByText('dev : 08c42b1')).toBeInTheDocument()
    unmount()

    health({ env: 'production', commit: 'abc', version: '1.5.0' })
    const second = renderBar()
    expect(screen.getByText('v1.5.0')).toBeInTheDocument()
    second.unmount()

    health({ env: 'dev', commit: 'unknown', version: 'unknown' })
    renderBar()
    expect(document.querySelector('[data-slot="env-chip"]')).toBeNull()
  })

  it('is hidden when narrow', () => {
    health({ env: 'dev', commit: '08c42b1e9', version: 'unknown' })
    renderBar({ props: { narrow: true } })
    expect(screen.queryByText('dev : 08c42b1')).toBeNull()
  })
})

describe('actions', () => {
  it('renders the notifications slot and leaves User guide to the user menu', () => {
    renderBar({ path: '/experiments?x=1' })
    expect(screen.getByText('bell')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: tr('common.userMenu.userGuide') })).toBeNull()
  })
})
