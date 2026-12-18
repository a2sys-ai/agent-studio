import { useTranslation } from 'react-i18next'

import { useAuthMethods, useMe } from '@/api/queries/auth'
import { useUpdateUser, useUsers, type User } from '@/api/queries/users'
import { enabledIn, usersExtensions } from '@/auth/extensions'
import { GitHubMark } from '@/components/GitHubMark'
import { InfoTip } from '@/components/InfoTip'
import { PageHeader } from '@/components/PageHeader'
import { Tooltip } from '@/components/Tooltip'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { isAdmin, roleOf, type RoleName } from '@/lib/access'
import { DeleteUser } from '@/routes/users/DeleteUser'
import { monthDayTime } from '@/routes/workflows/format'

const ROLES: RoleName[] = ['admin', 'member', 'viewer']

/** A GitHub user's email is a numeric id, so once a login is known the login is shown. */
function AccountLabel({ user }: { user: User }) {
  if (user.sign_in_method !== 'github' || !user.account_name) return <>{user.email}</>
  return <span title={user.email}>@{user.account_name}</span>
}

const PROVIDERS: Record<User['sign_in_method'], string> = {
  google: 'Google',
  github: 'GitHub',
  password: 'Password',
}

function ProviderLabel({ method }: { method: User['sign_in_method'] }) {
  if (method !== 'github') return <>{PROVIDERS[method]}</>
  return (
    <span className="inline-flex items-center gap-1.5">
      <GitHubMark />
      {PROVIDERS[method]}
    </span>
  )
}

/** Disabled controls get no hover, so the wrapping span shows the reason. */
function Explained({ reason, children }: { reason?: string; children: React.ReactNode }) {
  if (!reason) return <>{children}</>
  return (
    <Tooltip label={reason} className="max-w-60">
      <span tabIndex={0} className="inline-flex">
        {children}
      </span>
    </Tooltip>
  )
}

/** The user list API is admin only, so non-admins see a note without a request. */
export function UsersPage() {
  const { t } = useTranslation()
  const { data: me } = useMe()
  if (!isAdmin(me))
    return (
      <>
        <PageHeader eyebrow="Admin" title="Users" />
        <Empty>
          <EmptyTitle>{t('users.page.adminOnlyTitle')}</EmptyTitle>
          <EmptyDescription>{t('users.page.adminOnlyDescription')}</EmptyDescription>
        </Empty>
      </>
    )
  return <UserList myEmail={me?.email} />
}

function UserList({ myEmail }: { myEmail: string | undefined }) {
  const { t } = useTranslation()
  const { data: users, isPending, error } = useUsers()
  const extensions = enabledIn(usersExtensions, useAuthMethods().data)
  const update = useUpdateUser()
  const admins = (users ?? []).filter((user) => roleOf(user.role) === 'admin').length

  return (
    <>
      <PageHeader
        eyebrow="Admin"
        title="Users"
        description={t('users.page.description')}
        actions={extensions.map(({ method, Header }) => (
          <Header key={method} />
        ))}
      />
      {update.error && (
        <p role="alert" className="mb-3 text-sm text-crit">
          {update.error.message}
        </p>
      )}
      {isPending && <Skeleton className="h-64" />}
      {error && (
        <Empty>
          <EmptyTitle>Users could not be loaded</EmptyTitle>
          <EmptyDescription>{error.message}</EmptyDescription>
        </Empty>
      )}
      {users && (
        <Table className="min-w-[740px]">
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>Account</TableHead>
              <TableHead>Sign-in</TableHead>
              <TableHead>
                <span className="inline-flex items-center gap-1">
                  Role <InfoTip text={t('users.page.roleTip')} />
                </span>
              </TableHead>
              <TableHead>Last sign-in</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {users.map((user) => {
              const role = roleOf(user.role)
              const last = role === 'admin' && admins === 1
              return (
                <TableRow key={user.email}>
                  <TableCell>
                    <span className="font-medium">{user.name}</span>
                    {user.email === myEmail && (
                      <span className="text-xs text-muted-foreground"> {t('users.page.me')}</span>
                    )}
                  </TableCell>
                  <TableCell className="font-mono text-xs">
                    <AccountLabel user={user} />
                  </TableCell>
                  <TableCell>
                    <ProviderLabel method={user.sign_in_method} />
                  </TableCell>
                  <TableCell>
                    <Explained reason={last ? t('users.page.lastAdmin') : undefined}>
                      <Select
                        value={role}
                        disabled={last || update.isPending}
                        onValueChange={(next) =>
                          update.mutate({ email: user.email, patch: { role: next as RoleName } })
                        }
                      >
                        <SelectTrigger
                          size="sm"
                          className="w-[130px]"
                          aria-label={t('users.page.roleLabel', { name: user.name })}
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {ROLES.map((name) => (
                            <SelectItem key={name} value={name}>
                              {name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </Explained>
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    {user.last_login_at ? monthDayTime(user.last_login_at) : 'Never'}
                  </TableCell>
                  <TableCell className="text-right">
                    <span className="inline-flex gap-2">
                      {extensions.map(({ method, RowAction }) => (
                        <RowAction key={method} user={user} myEmail={myEmail} />
                      ))}
                      <DeleteUser user={user} myEmail={myEmail} />
                    </span>
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      )}
    </>
  )
}
