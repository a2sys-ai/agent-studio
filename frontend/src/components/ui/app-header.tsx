import * as React from 'react'
import { BellIcon, PanelLeftIcon, SearchIcon } from 'lucide-react'

import { cn } from '@/lib/utils'

function AppHeader({ className, ...props }: React.ComponentProps<'header'>) {
  return (
    <header
      data-slot="app-header"
      className={cn('flex h-12 shrink-0 items-center gap-3 border-b bg-card pr-4', className)}
      {...props}
    />
  )
}

function AppLogo({ className, ...props }: React.ComponentProps<'span'>) {
  return (
    <span
      aria-hidden="true"
      data-slot="app-logo"
      className={cn(
        "relative size-6 shrink-0 rounded-[7px] bg-[linear-gradient(135deg,var(--primary),var(--chart-4))] after:absolute after:inset-[6px] after:rounded-[3px] after:border-[1.6px] after:border-white/85 after:content-['']",
        className,
      )}
      {...props}
    />
  )
}

type BrandMode = 'expanded' | 'collapsed' | 'narrow'

// The left cell matches the sidebar width (w-48 open, w-14
// collapsed) so the borders line up. Narrow means below 768px.
function AppHeaderBrand({
  mode = 'expanded',
  name = 'Agent Studio',
  onToggleSidebar,
  className,
  ...props
}: React.ComponentProps<'div'> & { mode?: BrandMode; name?: string; onToggleSidebar?: () => void }) {
  const toggleLabel = mode === 'collapsed' ? 'Expand sidebar' : 'Collapse sidebar'
  return (
    <div
      data-slot="app-header-brand"
      data-mode={mode}
      className={cn(
        'flex h-full shrink-0 items-center gap-2',
        mode === 'expanded' && 'mr-2 w-48 overflow-hidden border-r px-3',
        mode === 'collapsed' && 'mr-2 w-14 justify-center border-r',
        mode === 'narrow' && 'pl-3',
        className,
      )}
      {...props}
    >
      <button
        type="button"
        aria-label={toggleLabel}
        title={toggleLabel}
        onClick={onToggleSidebar}
        className="grid size-8 shrink-0 place-items-center rounded-md text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        <PanelLeftIcon className="size-4" />
      </button>
      {mode !== 'collapsed' && <AppLogo />}
      {mode === 'expanded' && (
        <span className="text-[14px] font-semibold tracking-[-0.01em] whitespace-nowrap">{name}</span>
      )}
    </div>
  )
}

function AppHeaderNav({ className, ...props }: React.ComponentProps<'div'>) {
  return <div data-slot="app-header-nav" className={cn('flex min-w-0 flex-1', className)} {...props} />
}

function AppHeaderActions({ className, ...props }: React.ComponentProps<'div'>) {
  return (
    <div data-slot="app-header-actions" className={cn('flex shrink-0 items-center gap-1.5', className)} {...props} />
  )
}

// Deployment environment and commit; moves into the sidebar on narrow screens.
function EnvChip({ className, ...props }: React.ComponentProps<'span'>) {
  return (
    <span
      data-slot="env-chip"
      className={cn(
        'mr-1 rounded-[4px] border bg-muted px-1.5 font-mono text-[10.5px] whitespace-nowrap text-muted-foreground',
        className,
      )}
      {...props}
    />
  )
}

function HeaderSearchButton({
  shortcut = '⌘K',
  className,
  children = 'Search',
  ...props
}: React.ComponentProps<'button'> & { shortcut?: string }) {
  return (
    <button
      type="button"
      data-slot="header-search-button"
      aria-keyshortcuts="Meta+K"
      className={cn(
        'inline-flex h-8 w-60 items-center gap-2 rounded-md border border-input bg-card pr-1.5 pl-2.5 text-left text-[13px] text-subtle outline-none hover:border-muted-foreground/40 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50',
        className,
      )}
      {...props}
    >
      <SearchIcon className="size-4 shrink-0" />
      <span className="flex-1">{children}</span>
      <kbd className="rounded-[4px] border bg-muted px-1.5 font-mono text-[11px] leading-[18px] text-muted-foreground">
        {shortcut}
      </kbd>
    </button>
  )
}

function HeaderIconButton({ className, ...props }: React.ComponentProps<'button'>) {
  return (
    <button
      type="button"
      data-slot="header-icon-button"
      title={props['aria-label']}
      className={cn(
        'relative inline-grid size-8 shrink-0 place-items-center rounded-md border border-input bg-secondary text-muted-foreground outline-none hover:text-foreground hover:brightness-95 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 aria-expanded:border-primary-line aria-expanded:bg-primary-weak aria-expanded:text-primary [&_svg]:size-4',
        className,
      )}
      {...props}
    />
  )
}

function NotificationButton({
  count = 0,
  ...props
}: Omit<React.ComponentProps<'button'>, 'children'> & { count?: number }) {
  return (
    <HeaderIconButton aria-label={count > 0 ? `Notifications, ${count} unread` : 'Notifications'} {...props}>
      <BellIcon />
      {count > 0 && (
        <span
          aria-hidden="true"
          data-slot="notification-badge"
          className="absolute -top-1.5 -right-1.5 grid h-4 min-w-4 place-items-center rounded-full bg-primary px-1 text-[10px] font-medium text-primary-foreground ring-2 ring-card"
        >
          {count}
        </span>
      )}
    </HeaderIconButton>
  )
}

function UserAvatar({ className, ...props }: React.ComponentProps<'button'>) {
  return (
    <button
      type="button"
      data-slot="user-avatar"
      aria-label="User"
      className={cn(
        'grid size-7 shrink-0 place-items-center rounded-full bg-chart-4 text-[11px] font-medium text-white outline-none focus-visible:ring-3 focus-visible:ring-ring/50',
        className,
      )}
      {...props}
    />
  )
}

export {
  AppHeader,
  AppLogo,
  AppHeaderBrand,
  AppHeaderNav,
  AppHeaderActions,
  EnvChip,
  HeaderSearchButton,
  HeaderIconButton,
  NotificationButton,
  UserAvatar,
}
