import * as React from 'react'

import { cn } from '@/lib/utils'

function AppShell({
  header,
  sidebar,
  className,
  children,
  ...props
}: React.ComponentProps<'div'> & { header: React.ReactNode; sidebar: React.ReactNode }) {
  return (
    <div data-slot="app-shell" className={cn('flex h-svh flex-col bg-background', className)} {...props}>
      {header}
      <div className="flex min-h-0 flex-1">
        {sidebar}
        <main className="min-w-0 flex-1 overflow-auto">{children}</main>
      </div>
    </div>
  )
}

const SidebarCollapsedContext = React.createContext(false)

// Same width as the left cell of AppHeaderBrand (w-48 open, w-14 collapsed).
function AppSidebar({
  collapsed = false,
  className,
  ...props
}: React.ComponentProps<'nav'> & { collapsed?: boolean }) {
  return (
    <SidebarCollapsedContext.Provider value={collapsed}>
      <nav
        data-slot="app-sidebar"
        data-collapsed={collapsed}
        className={cn(
          'box-border shrink-0 overflow-y-auto border-r bg-card py-1.5',
          collapsed ? 'w-14 px-2' : 'w-48 px-2.5',
          className,
        )}
        {...props}
      />
    </SidebarCollapsedContext.Provider>
  )
}

function AppSidebarSection({
  label,
  className,
  children,
  ...props
}: React.ComponentProps<'div'> & { label: string }) {
  const collapsed = React.useContext(SidebarCollapsedContext)
  return (
    <div data-slot="app-sidebar-section" role="group" aria-label={label} className={className} {...props}>
      {collapsed ? (
        <i aria-hidden="true" className="mx-1 my-2 block h-px bg-border" />
      ) : (
        <p className="px-2 pt-3 pb-1.5 text-xs font-medium text-subtle">{label}</p>
      )}
      {children}
    </div>
  )
}

function AppSidebarItem({
  icon,
  active = false,
  className,
  children,
  ...props
}: React.ComponentProps<'a'> & { icon: React.ReactNode; active?: boolean }) {
  const collapsed = React.useContext(SidebarCollapsedContext)
  const label = typeof children === 'string' ? children : undefined
  return (
    <a
      data-slot="app-sidebar-item"
      data-active={active}
      aria-current={active ? 'page' : undefined}
      title={collapsed ? label : undefined}
      className={cn(
        'flex h-[30px] items-center rounded-lg text-[13px] outline-none focus-visible:ring-3 focus-visible:ring-ring/50 [&_svg]:size-4 [&_svg]:shrink-0',
        collapsed ? 'justify-center' : 'gap-2.5 px-2',
        active
          ? 'bg-primary-weak font-medium text-primary'
          : 'text-muted-foreground hover:bg-accent hover:text-foreground',
        className,
      )}
      {...props}
    >
      {icon}
      {collapsed ? <span className="sr-only">{children}</span> : children}
    </a>
  )
}

export { AppShell, AppSidebar, AppSidebarSection, AppSidebarItem }
