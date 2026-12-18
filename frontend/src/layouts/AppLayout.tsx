import { Database, FlaskConical, type LucideIcon } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { NavLink, Outlet, useLocation } from 'react-router'

import { buildNav, NAV_GROUP_LABELS } from '@/app/screens'
import { cn } from '@/lib/utils'

import { CrumbsProvider, type Crumb } from './crumbs'
import { NotificationsMenu } from './NotificationsMenu'
import { TopBar } from './TopBar'

/** Only top-level sidebar screens need an icon. */
const ICONS: Record<string, LucideIcon> = {
  '/experiments': FlaskConical,
  '/datasets': Database,
}

const SIDEBAR_ID = 'app-sidebar'
const SIDEBAR_KEY = 'studio-sidebar'
const NARROW_QUERY = '(max-width: 767px)'

function readCollapsed() {
  try {
    return localStorage.getItem(SIDEBAR_KEY) === 'collapsed'
  } catch {
    return false
  }
}

function writeCollapsed(collapsed: boolean) {
  try {
    localStorage.setItem(SIDEBAR_KEY, collapsed ? 'collapsed' : 'open')
  } catch {
    // Even if storage is blocked, it stays collapsed for this page view.
  }
}

/** jsdom has no matchMedia, so treat it as a wide screen. */
function useNarrow() {
  const [narrow, setNarrow] = useState(
    () => typeof window.matchMedia === 'function' && window.matchMedia(NARROW_QUERY).matches,
  )
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const query = window.matchMedia(NARROW_QUERY)
    const onChange = () => setNarrow(query.matches)
    onChange()
    query.addEventListener('change', onChange)
    return () => query.removeEventListener('change', onChange)
  }, [])
  return narrow
}

export function AppLayout() {
  const { t } = useTranslation()
  const sections = buildNav()
  const { pathname } = useLocation()
  const narrow = useNarrow()
  const [collapsed, setCollapsed] = useState(readCollapsed)
  // Bumped on every click of the current menu item so the screen remounts.
  const [remountNonce, setRemountNonce] = useState(0)

  // Holds the path where the drawer opened; navigating changes the path and closes it,
  // so menu clicks and Back need no separate handling.
  const [openedAt, setOpenedAt] = useState<string | null>(null)
  const drawerOpen = narrow && openedAt === pathname
  const setDrawer = (next: boolean) => setOpenedAt(next ? pathname : null)

  useEffect(() => {
    if (!drawerOpen) return
    const onKeyDown = (event: KeyboardEvent) => {
      // A menu open inside the drawer handles its own Escape first.
      if (event.key === 'Escape' && !event.defaultPrevented) setOpenedAt(null)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      // 닫힐 때 초점이 서랍 안에 있었다면 보이는 메뉴 버튼으로 돌려 놓는다. 브라우저가
      // 닫힌 서랍에서 초점을 먼저 빼 body 에 남긴 경우도 같다.
      const focused = document.activeElement
      const inDrawer = document.getElementById(SIDEBAR_ID)?.contains(focused)
      if (!inDrawer && focused && focused !== document.body) return
      document.querySelector<HTMLElement>(`button[aria-controls="${SIDEBAR_ID}"]`)?.focus()
    }
  }, [drawerOpen])

  const rail = !narrow && collapsed
  const sidebarOpen = narrow ? drawerOpen : !collapsed

  function toggleSidebar() {
    if (narrow) return setDrawer(!drawerOpen)
    writeCollapsed(!collapsed)
    setCollapsed(!collapsed)
  }

  const activeScreen = sections
    .flatMap((section) => section.screens)
    .find((screen) => pathname === screen.path || pathname.startsWith(`${screen.path}/`))
  const fallbackCrumb: Crumb | null =
    activeScreen && pathname !== activeScreen.path
      ? { to: activeScreen.path, label: activeScreen.title }
      : null

  return (
    <CrumbsProvider>
      <div className="grid min-h-screen grid-cols-[auto_1fr] grid-rows-[auto_1fr] max-md:grid-cols-1">
        <div className="sticky top-0 z-30 col-span-full">
          <TopBar
            sidebarOpen={sidebarOpen}
            narrow={narrow}
            onToggleSidebar={toggleSidebar}
            notifications={<NotificationsMenu />}
            fallbackCrumb={fallbackCrumb}
          />
        </div>

        {/* Only while the drawer is open, so clicking outside closes it. */}
        {drawerOpen && (
          <button
            type="button"
            aria-hidden="true"
            tabIndex={-1}
            data-slot="drawer-backdrop"
            onClick={() => setDrawer(false)}
            className="fixed inset-x-0 top-12 bottom-0 z-40 bg-black/50 md:hidden"
          />
        )}

        <aside
          id={SIDEBAR_ID}
          // 닫힌 서랍은 화면 밖에 있으니 Tab 으로도 들어가지 않게 한다.
          inert={narrow && !drawerOpen}
          className={cn(
            'sticky top-12 flex h-[calc(100vh-48px)] flex-col border-r border-sidebar-border bg-sidebar',
            rail ? 'w-14' : 'w-56',
            // On narrow screens it leaves the flow and becomes a drawer.
            'max-md:fixed max-md:top-12 max-md:z-50 max-md:w-56 max-md:transition-transform',
            drawerOpen ? 'max-md:translate-x-0' : 'max-md:-translate-x-full',
          )}
        >
          <nav
            aria-label={t('common.appLayout.mainMenu')}
            className={cn(
              'flex flex-1 flex-col gap-px overflow-y-auto pt-2.5 pb-1.5',
              rail ? 'px-1.5' : 'px-2.5',
            )}
          >
            {sections.map((section) => (
              <div key={section.group} className="flex flex-col gap-px">
                {!rail && (
                  <p className="px-2 pt-3 pb-1.5 text-xs leading-normal font-medium text-subtle">
                    {NAV_GROUP_LABELS[section.group]}
                  </p>
                )}
                {section.screens.map((screen) => {
                  const Icon = ICONS[screen.path]
                  return (
                    <NavLink
                      key={screen.path}
                      to={screen.path}
                      aria-label={rail ? screen.title : undefined}
                      // Screens without content yet are dimmed but still clickable.
                      title={
                        screen.ready
                          ? rail
                            ? screen.title
                            : undefined
                          : t('common.appLayout.comingSoon')
                      }
                      onClick={() => {
                        if (screen.path === pathname) setRemountNonce((n) => n + 1)
                      }}
                      className={({ isActive }) =>
                        cn(
                          'flex h-[30px] items-center gap-2.5 rounded-lg px-2 text-[13px] text-muted-foreground transition-colors hover:bg-accent hover:text-foreground',
                          rail && 'justify-center',
                          !screen.ready && 'text-subtle',
                          isActive && 'bg-primary-weak font-medium text-primary',
                        )
                      }
                    >
                      {Icon && <Icon className="size-4 shrink-0" />}
                      {!rail && screen.title}
                    </NavLink>
                  )
                })}
              </div>
            ))}
          </nav>
          {/* The icon rail is too narrow for text, so the line shows only when the sidebar is wide. */}
          {!rail && (
            <p className="mx-2.5 border-t border-sidebar-border p-2 text-xs text-muted-foreground">
              Copyright © 2026{' '}
              <a
                href="https://a2sys.ai"
                target="_blank"
                rel="noreferrer"
                className="rounded-sm underline underline-offset-2 outline-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                a2sys
              </a>
            </p>
          )}
        </aside>

        <main className="w-full min-w-0 px-7 py-5.5 max-md:px-4">
          <div key={remountNonce}>
            <Outlet />
          </div>
        </main>
      </div>
    </CrumbsProvider>
  )
}
