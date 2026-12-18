import { PanelLeftIcon } from 'lucide-react'
import { Fragment, useState, type ReactNode } from 'react'
import { Link } from 'react-router'

import { type Health, useHealth } from '@/api/queries/health'
import { HOME_PATH } from '@/app/screens'
import { LanguageMenu } from '@/components/LanguageMenu'
import { ThemeToggle } from '@/components/ThemeToggle'
import {
  AppHeader,
  AppHeaderActions,
  AppHeaderNav,
  AppLogo,
  EnvChip,
} from '@/components/ui/app-header'
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbSeparator,
} from '@/components/ui/breadcrumb'
import { cn } from '@/lib/utils'

import { useCurrentCrumbs, type Crumb } from './crumbs'
import { UserMenu } from './UserMenu'

const SIDEBAR_ID = 'app-sidebar'

function releaseLabel({ version }: Health) {
  return version !== 'unknown' ? `v${version}` : null
}

function commitLabel({ env, commit }: Health) {
  return commit && commit !== 'unknown' ? `${env} : ${commit.slice(0, 7)}` : null
}

/** production 은 릴리스 버전, 나머지 환경은 환경과 짧은 commit. */
function useEnvLabel() {
  const { data } = useHealth()
  return data && (data.env === 'production' ? releaseLabel(data) : commitLabel(data))
}

function toggleLabel(narrow: boolean, sidebarOpen: boolean) {
  if (narrow) return sidebarOpen ? 'Close menu' : 'Open menu'
  return sidebarOpen ? 'Collapse sidebar' : 'Expand sidebar'
}

function CrumbLink({ crumb }: { crumb: Crumb }) {
  return (
    <BreadcrumbItem>
      <BreadcrumbLink asChild>
        <Link to={crumb.to}>{crumb.label}</Link>
      </BreadcrumbLink>
      {crumb.suffix && <span className="ml-1 shrink-0 text-subtle">{crumb.suffix}</span>}
    </BreadcrumbItem>
  )
}

export function TopBar({
  sidebarOpen,
  narrow,
  onToggleSidebar,
  notifications,
  fallbackCrumb,
}: {
  sidebarOpen: boolean
  narrow: boolean
  onToggleSidebar: () => void
  notifications: ReactNode
  fallbackCrumb: Crumb | null
}) {
  const [userMenuOpen, setUserMenuOpen] = useState(false)
  const envLabel = useEnvLabel()
  const published = useCurrentCrumbs()
  const crumbs = published ?? (fallbackCrumb ? [fallbackCrumb] : [])
  const label = toggleLabel(narrow, sidebarOpen)

  return (
    <AppHeader className="max-md:pr-3">
      <div
        data-slot="app-header-brand"
        className={cn(
          'flex h-full shrink-0 items-center gap-2',
          narrow ? 'pl-3' : cn('mr-2 border-r px-3', sidebarOpen ? 'w-56' : 'w-14 justify-center'),
        )}
      >
        <button
          type="button"
          aria-label={label}
          title={label}
          aria-expanded={sidebarOpen}
          aria-controls={SIDEBAR_ID}
          onClick={onToggleSidebar}
          className="grid size-8 shrink-0 place-items-center rounded-md text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50"
        >
          <PanelLeftIcon className="size-4" />
        </button>
        {(narrow || sidebarOpen) && (
          <Link to={HOME_PATH} aria-label="Agent Studio" className="flex items-center gap-2">
            <AppLogo />
            {!narrow && (
              <span className="text-[14px] font-semibold tracking-[-0.01em] whitespace-nowrap">
                Agent Studio
              </span>
            )}
          </Link>
        )}
      </div>

      <AppHeaderNav>
        <Breadcrumb>
          <BreadcrumbList>
            {narrow && crumbs.length > 1 && (
              <>
                <BreadcrumbItem>…</BreadcrumbItem>
                <BreadcrumbSeparator />
              </>
            )}
            {(narrow ? crumbs.slice(-1) : crumbs).map((crumb, i) => (
              <Fragment key={crumb.to}>
                {i > 0 && <BreadcrumbSeparator />}
                <CrumbLink crumb={crumb} />
              </Fragment>
            ))}
          </BreadcrumbList>
        </Breadcrumb>
      </AppHeaderNav>

      <AppHeaderActions>
        {!narrow && envLabel && <EnvChip>{envLabel}</EnvChip>}
        {notifications}
        {!narrow && (
          <>
            <ThemeToggle />
            <LanguageMenu />
          </>
        )}
        <UserMenu open={userMenuOpen} onOpenChange={setUserMenuOpen} narrow={narrow} />
      </AppHeaderActions>
    </AppHeader>
  )
}
