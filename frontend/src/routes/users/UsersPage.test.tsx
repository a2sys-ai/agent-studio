import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { User } from '@/api/queries/users'
import { usersExtensions } from '@/auth/extensions'
import { UsersPage } from '@/routes/users/UsersPage'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { SIGNED_IN_ME } from '@/test/setup'
import { tr } from '@/test/tr'

const passwordInstalled = usersExtensions.length > 0

const person = (email: string, name: string, role: User['role'], over: Partial<User> = {}) => ({
  email,
  name,
  role,
  sign_in_method: 'google' as const,
  last_login_at: '2026-11-19T04:02:00',
  ...over,
})
const USERS: User[] = [
  person('admin@example.com', 'Admin', 'admin'),
  person('other@example.com', 'Other', 'member'),
  person('reader@example.com', 'Reader', 'viewer'),
  person(SIGNED_IN_ME.email, SIGNED_IN_ME.name, 'member'),
]

function renderPage(
  role: User['role'],
  users: User[] = USERS,
  methods: string[] = ['google', 'github'],
  deleteReply: () => Response | Promise<Response> = () => new Response(null, { status: 204 }),
) {
  const patched: { url: string; body: unknown }[] = []
  const listed: string[] = []
  const deleted: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input as Request
      if (request.url.includes('/api/auth/methods')) return json({ methods })
      if (request.url.includes('/api/auth/me')) return json({ ...SIGNED_IN_ME, role })
      if (request.method === 'DELETE') {
        deleted.push(request.url)
        return deleteReply()
      }
      if (request.method === 'PATCH') {
        patched.push({ url: request.url, body: JSON.parse(await request.text()) })
        return json(users[1])
      }
      listed.push(request.url)
      return json(users)
    }),
  )
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <UsersPage />
    </QueryClientProvider>,
  )
  return { patched, listed, deleted }
}

afterEach(() => vi.unstubAllGlobals())

describe('UsersPage', () => {
  it.each(['member', 'viewer'] as const)(
    'tells a %s that only an admin sees the list, without asking for it',
    async (role) => {
      const { listed } = renderPage(role)

      expect(await screen.findByText(tr('users.page.adminOnlyTitle'))).toBeInTheDocument()
      expect(screen.queryByRole('table')).not.toBeInTheDocument()
      expect(listed).toEqual([])
    },
  )

  it('shows an admin every user with the last sign-in and marks the admin', async () => {
    renderPage('admin')

    const row = await screen.findByRole('row', { name: new RegExp(SIGNED_IN_ME.email) })
    expect(within(row).getByText(tr('users.page.me'))).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: /Last sign-in/ })).toBeInTheDocument()
  })

  it('lets an admin change a role and shows no separate Dataset admin mark', async () => {
    const { patched } = renderPage('admin')

    await userEvent.click(
      await screen.findByRole('combobox', { name: tr('users.page.roleLabel', { name: 'Other' }) }),
    )
    await userEvent.click(await screen.findByRole('option', { name: 'admin' }))

    await waitFor(() => expect(patched).toHaveLength(1))
    expect(patched[0].url).toContain('/api/users/other%40example.com')
    expect(patched[0].body).toEqual({ role: 'admin' })
    expect(screen.queryByRole('columnheader', { name: /Dataset admin/ })).not.toBeInTheDocument()
  })

  it('locks the role of the last admin', async () => {
    renderPage('admin')

    expect(
      await screen.findByRole('combobox', { name: tr('users.page.roleLabel', { name: 'Admin' }) }),
    ).toBeDisabled()
    expect(
      screen.getByRole('combobox', { name: tr('users.page.roleLabel', { name: 'Other' }) }),
    ).toBeEnabled()
  })

  it('opens the role of an admin once another admin exists', async () => {
    renderPage('admin', [...USERS, person('second@example.com', 'Second', 'admin')])

    expect(
      await screen.findByRole('combobox', { name: tr('users.page.roleLabel', { name: 'Admin' }) }),
    ).toBeEnabled()
  })

  it('names a GitHub user by login instead of the numeric email', async () => {
    renderPage('admin', [
      ...USERS,
      person('42@users.noreply.github.com', 'Octo', 'member', {
        sign_in_method: 'github',
        account_name: 'octo-user',
      }),
      person('7@users.noreply.github.com', 'Seven', 'member', { sign_in_method: 'github' }),
    ])

    expect(await screen.findByRole('columnheader', { name: 'Account' })).toBeInTheDocument()
    const row = screen.getByRole('row', { name: /Octo/ })
    expect(within(row).getByText('@octo-user')).toHaveAttribute(
      'title',
      '42@users.noreply.github.com',
    )
    expect(screen.queryByText('42@users.noreply.github.com')).not.toBeInTheDocument()
    // Users whose login is not known yet show as email until they sign in again.
    expect(screen.getByText('7@users.noreply.github.com')).toBeInTheDocument()
  })

  it('shows how each user signed in', async () => {
    renderPage('admin', [
      person('admin@example.com', 'Admin', 'admin'),
      person('42@users.noreply.github.com', 'Octo', 'member', {
        sign_in_method: 'github',
        account_name: 'octo-user',
      }),
    ])

    expect(await screen.findByRole('columnheader', { name: 'Sign-in' })).toBeInTheDocument()
    expect(
      within(screen.getByRole('row', { name: /admin@example\.com/ })).getByText('Google'),
    ).toBeInTheDocument()
    expect(within(screen.getByRole('row', { name: /Octo/ })).getByText('GitHub')).toBeVisible()
  })

  describe('delete', () => {
    it('offers Delete on every row but the admin’s own', async () => {
      renderPage('admin')

      await screen.findByRole('row', { name: /Other/ })
      expect(screen.getByRole('button', { name: 'Other 삭제' })).toBeEnabled()
      expect(screen.getByRole('button', { name: 'Admin 삭제' })).toBeEnabled()
      expect(
        screen.queryByRole('button', { name: `${SIGNED_IN_ME.name} 삭제` }),
      ).not.toBeInTheDocument()
    })

    it('says what is removed and what stays, then deletes and reloads the list', async () => {
      const { deleted, listed } = renderPage('admin')

      await userEvent.click(await screen.findByRole('button', { name: 'Other 삭제' }))
      const dialog = await screen.findByRole('dialog', { name: tr('users.delete.title') })
      expect(within(dialog).getByText(tr('users.delete.gone'))).toBeVisible()
      expect(within(dialog).getByText(tr('users.delete.kept'))).toBeVisible()
      expect(within(dialog).getByText(tr('users.delete.sameEmail'))).toBeVisible()
      const before = listed.length
      await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
      expect(deleted).toHaveLength(1)
      expect(deleted[0]).toContain('/api/users/other%40example.com')
      expect(listed.length).toBeGreaterThan(before)
    })

    it('keeps the dialog open with the reason when the server refuses', async () => {
      const { deleted, listed } = renderPage('admin', USERS, ['google'], () =>
        json({ code: 'cannot_delete_last_admin', message: 'server text' }, 409),
      )

      await userEvent.click(await screen.findByRole('button', { name: 'Other 삭제' }))
      const dialog = await screen.findByRole('dialog')
      const before = listed.length
      await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

      const alert = await within(dialog).findByRole('alert')
      expect(alert).toHaveTextContent(tr('users.delete.failed'))
      expect(alert).toHaveTextContent(tr('common.apiError.cannotDeleteLastAdmin'))
      expect(deleted).toHaveLength(1)
      await waitFor(() => expect(listed.length).toBeGreaterThan(before))
    })

    it('shows only its own failure text when the server reason has no text in the language', async () => {
      renderPage('admin', USERS, ['google'], () =>
        json({ code: 'internal_error', message: 'The request could not be processed.' }, 500),
      )

      await userEvent.click(await screen.findByRole('button', { name: 'Other 삭제' }))
      const dialog = await screen.findByRole('dialog')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

      const alert = await within(dialog).findByRole('alert')
      expect(alert).toHaveTextContent(tr('users.delete.failed'))
      expect(alert).not.toHaveTextContent('could not be processed')
      expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeEnabled()
    })

    it('labels the Delete button as deleting while the request runs', async () => {
      renderPage('admin', USERS, ['google'], () => new Promise<Response>(() => {}))

      await userEvent.click(await screen.findByRole('button', { name: 'Other 삭제' }))
      const dialog = await screen.findByRole('dialog')
      await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

      expect(
        await within(dialog).findByRole('button', { name: tr('users.delete.deleting') }),
      ).toBeDisabled()
      expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeDisabled()
    })
  })

  describe('password sign-in', () => {
    const PASSWORD_USERS: User[] = [
      person('admin@example.com', 'Admin', 'admin', { sign_in_method: 'password' }),
      person('pw@example.com', 'Pw', 'member', { sign_in_method: 'password' }),
      person('g@example.com', 'Goog', 'member'),
      person(SIGNED_IN_ME.email, SIGNED_IN_ME.name, 'admin', { sign_in_method: 'password' }),
    ]

    it.skipIf(!passwordInstalled)(
      'offers Reset password only on the rows of other people who sign in with a password',
      async () => {
        renderPage('admin', PASSWORD_USERS, ['password'])

        await screen.findByRole('row', { name: /Pw/ })
        const rows = screen.getAllByRole('row').slice(1)
        const withButton = rows
          .filter((row) => within(row).queryByRole('button', { name: /Reset password/ }))
          .map((row) => within(row).getAllByRole('cell')[1].textContent)
        expect(withButton).toEqual(['admin@example.com', 'pw@example.com'])
      },
    )

    it.skipIf(!passwordInstalled)('shows Add user to an admin and to nobody else', async () => {
      renderPage('admin', PASSWORD_USERS, ['password'])
      expect(await screen.findByRole('button', { name: /Add user/ })).toBeInTheDocument()
    })

    it('shows no Add user to a member', async () => {
      renderPage('member', PASSWORD_USERS, ['password'])

      await screen.findByText(tr('users.page.adminOnlyTitle'))
      expect(screen.queryByRole('button', { name: /Add user/ })).not.toBeInTheDocument()
    })

    it('shows neither button when the server does not offer password sign-in', async () => {
      renderPage('admin', PASSWORD_USERS, ['google'])

      await screen.findByRole('row', { name: /Pw/ })
      expect(screen.queryByRole('button', { name: /Add user/ })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /Reset password/ })).not.toBeInTheDocument()
    })

    it('writes Never where nobody has signed in yet', async () => {
      renderPage('admin', [person('new@example.com', 'New', 'member', { last_login_at: null })])
      expect(await screen.findByText('Never')).toBeInTheDocument()
    })
  })
})
