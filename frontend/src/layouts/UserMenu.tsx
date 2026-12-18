import {
  BookOpen,
  Bug,
  ChevronDown,
  Globe,
  LogOut,
  Moon,
  SlidersVertical,
  Sun,
  Users,
} from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate } from 'react-router'

import { useLogout, useMe } from '@/api/queries/auth'
import { useHealth } from '@/api/queries/health'
import { GUIDE_PATH } from '@/app/screens'
import { UserAvatar } from '@/components/ui/app-header'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Tag } from '@/components/ui/tag'
import { useTheme } from '@/hooks/useTheme'
import { LANGUAGES, nativeName, setLanguage, type Language } from '@/i18n'
import { isAdmin, roleOf, type RoleName } from '@/lib/access'
import { cn } from '@/lib/utils'

function RoleTag({ role }: { role: RoleName }) {
  if (role === 'admin') return <Tag color="violet">admin</Tag>
  if (role === 'viewer') return <Tag color="amber">viewer</Tag>
  return <Tag>member</Tag>
}

export function UserMenu({
  open,
  onOpenChange,
  narrow = false,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** A narrow screen has no room for the theme and language buttons in the top bar, so they are here. */
  narrow?: boolean
}) {
  const { t, i18n } = useTranslation()
  const { theme, toggle } = useTheme()
  const [languageOpen, setLanguageOpen] = useState(false)
  const navigate = useNavigate()
  const { data: me } = useMe()
  const logout = useLogout()
  const { data: health } = useHealth()
  if (!me) return <UserAvatar />

  const initial = (me.name || me.email).charAt(0).toUpperCase()

  function go(path: string) {
    navigate(path)
    onOpenChange(false)
  }

  return (
    <DropdownMenu
      open={open}
      onOpenChange={(next) => {
        // The language choice starts folded every time the menu opens.
        if (next) setLanguageOpen(false)
        onOpenChange(next)
      }}
    >
      <DropdownMenuTrigger asChild>
        <UserAvatar title={me.email} className="overflow-hidden">
          {me.picture_url ? (
            <img src={me.picture_url} alt="" className="size-full object-cover" />
          ) : (
            initial
          )}
        </UserAvatar>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        className="flex w-64 flex-col gap-2.5 rounded-[12px] border-0 p-2.5 text-sm"
      >
        <div className="min-w-0 px-1 py-0.5">
          <div className="flex items-center gap-1.5">
            <p className="truncate font-medium">{me.name}</p>
            <RoleTag role={roleOf(me.role)} />
          </div>
          <p className="truncate text-xs text-muted-foreground">
            {me.demo ? t('common.userMenu.demo') : me.email}
          </p>
        </div>
        <div className="flex flex-col">
          {/* Shortened to Settings in the menu; the screen title is User Settings. */}
          <DropdownMenuItem onSelect={() => go('/settings')}>
            <SlidersVertical /> Settings
          </DropdownMenuItem>
          {isAdmin(me) && (
            <DropdownMenuItem onSelect={() => go('/users')}>
              <Users /> Users
            </DropdownMenuItem>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuItem asChild>
            {/* A new tab, so the screen being worked on stays open beside the guide. */}
            <Link to={GUIDE_PATH} target="_blank" rel="noreferrer">
              <BookOpen /> {t('common.userMenu.userGuide')}
            </Link>
          </DropdownMenuItem>
          {/* The server names the address with ISSUE_REPORT_URL; an empty one hides this. */}
          {health?.issue_report_url && (
            <DropdownMenuItem asChild>
              <a href={health.issue_report_url} target="_blank" rel="noreferrer">
                <Bug /> {t('common.userMenu.reportIssue')}
              </a>
            </DropdownMenuItem>
          )}
          {narrow && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={toggle}>
                {theme === 'dark' ? <Sun /> : <Moon />}
                {theme === 'dark' ? 'Light mode' : 'Dark mode'}
              </DropdownMenuItem>
              {/* The choice opens inside this menu: a narrow screen has no room for one beside it. */}
              <DropdownMenuItem
                aria-expanded={languageOpen}
                onSelect={(event) => {
                  event.preventDefault()
                  setLanguageOpen((shown) => !shown)
                }}
              >
                <Globe /> {t('common.languageMenu.label')}
                <span className="ml-auto text-xs font-medium text-muted-foreground">
                  {(i18n.resolvedLanguage as Language).toUpperCase()}
                </span>
                <ChevronDown
                  className={cn('text-muted-foreground', languageOpen && 'rotate-180')}
                />
              </DropdownMenuItem>
              {languageOpen && (
                <DropdownMenuRadioGroup
                  value={i18n.resolvedLanguage}
                  onValueChange={(value) => setLanguage(value as Language)}
                >
                  {LANGUAGES.map((language) => (
                    <DropdownMenuRadioItem
                      key={language}
                      value={language}
                      lang={language}
                      className="pl-8 data-[state=checked]:font-medium data-[state=checked]:text-primary"
                    >
                      {nativeName(language)}
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
              )}
            </>
          )}
          {!me.demo && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => logout.mutate()}>
                <LogOut /> Sign out
              </DropdownMenuItem>
            </>
          )}
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
