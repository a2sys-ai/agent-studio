import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { User } from '@/api/queries/users'
import { AddUser } from '@/auth/password/AddUser'
import { ResetPassword } from '@/auth/password/ResetPassword'
import i18n from '@/i18n'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { tr } from '@/test/tr'

type Sent = { method: string; path: string; body: unknown }

function stub(respond: (sent: Sent) => Response) {
  const sent: Sent[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const request = input as Request
      const entry = {
        method: request.method,
        path: new URL(request.url).pathname,
        body: request.method === 'GET' ? null : JSON.parse(await request.text()),
      }
      sent.push(entry)
      return respond(entry)
    }),
  )
  return sent
}

function error(status: number, message: string, detail?: unknown, code = 'x') {
  return json({ code, message, request_id: 'r', ...(detail ? { detail } : {}) }, status)
}

const TARGET: User = {
  email: 'pw@example.com',
  name: 'Pw',
  role: 'member',
  sign_in_method: 'password',
  last_login_at: null,
}

function renderInQueryClient(node: React.ReactNode) {
  render(<QueryClientProvider client={createTestQueryClient()}>{node}</QueryClientProvider>)
}

afterEach(() => vi.unstubAllGlobals())

describe('Add user dialog', () => {
  async function fillAndSubmit() {
    await userEvent.click(screen.getByRole('button', { name: /Add user/ }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'New Person')
    await userEvent.type(within(dialog).getByLabelText('Email'), 'new@example.com')
    await userEvent.type(within(dialog).getByLabelText('Initial password'), 'a long passphrase')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Add user' }))
    return dialog
  }

  it('sends the typed values with the member role and closes', async () => {
    const sent = stub(() => json({ ...TARGET, email: 'new@example.com' }, 201))
    renderInQueryClient(<AddUser />)

    await fillAndSubmit()

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(sent[0]).toEqual({
      method: 'POST',
      path: '/api/users',
      body: {
        name: 'New Person',
        email: 'new@example.com',
        role: 'member',
        password: 'a long passphrase',
      },
    })
  })

  it('shows the server message of a conflict and keeps the dialog open', async () => {
    stub(() => error(409, 'A user with this email already exists. Use a different email.'))
    renderInQueryClient(<AddUser />)

    const dialog = await fillAndSubmit()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'A user with this email already exists. Use a different email.',
    )
    expect(dialog).toBeInTheDocument()
  })

  it('puts a password rule message under the password field', async () => {
    const message = 'Use a password of at least 12 characters.'
    stub(() =>
      error(422, message, [{ loc: ['body', 'password'], msg: message, type: 'value_error' }]),
    )
    renderInQueryClient(<AddUser />)

    const dialog = await fillAndSubmit()

    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent(message)
    expect(
      within(dialog).getByLabelText('Initial password').closest('[data-slot=field]'),
    ).toContainElement(alert)
  })

  it('shows the language file text of a known code instead of the server sentence', async () => {
    const message = 'A user with this email already exists. Use a different email.'
    stub(() => error(409, message, undefined, 'email_taken'))
    renderInQueryClient(<AddUser />)

    const dialog = await fillAndSubmit()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      tr('common.apiError.emailTaken'),
    )
  })

  it('picks the field text by the code the server puts in the field item', async () => {
    const message = 'Use a password of at least 12 characters.'
    stub(() =>
      error(
        422,
        message,
        [{ loc: ['body', 'password'], msg: message, type: 'password_too_short' }],
        'password_too_short',
      ),
    )
    renderInQueryClient(<AddUser />)

    const dialog = await fillAndSubmit()

    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent(tr('common.apiError.passwordTooShort'))
    expect(
      within(dialog).getByLabelText('Initial password').closest('[data-slot=field]'),
    ).toContainElement(alert)
  })

  it('shows the dialog in Korean', async () => {
    renderInQueryClient(<AddUser />)

    await userEvent.click(screen.getByRole('button', { name: /Add user/ }))
    const dialog = await screen.findByRole('dialog')

    expect(dialog).toHaveTextContent(
      '사용자가 입력한 이메일로 로그인할 수 있도록 초기 비밀번호를 알려 주세요.',
    )
    expect(within(dialog).getByText('12자 이상 128자 이하로 설정해주세요.')).toBeInTheDocument()
  })

  it('keeps the English text on the English screen', async () => {
    await i18n.changeLanguage('en')
    renderInQueryClient(<AddUser />)

    await userEvent.click(screen.getByRole('button', { name: /Add user/ }))
    const dialog = await screen.findByRole('dialog')

    expect(dialog).toHaveTextContent(
      'Share the initial password so the user can sign in with this email.',
    )
    for (const label of ['Name', 'Email', 'Role', 'Initial password']) {
      expect(within(dialog).getByLabelText(label)).toBeInTheDocument()
    }
    expect(within(dialog).getByText('Use 12 to 128 characters.')).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
  })
})

describe('Reset password dialog', () => {
  async function fillAndSubmit() {
    await userEvent.click(screen.getByRole('button', { name: 'Reset password: Pw' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('New password'), 'another long passphrase')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reset password' }))
    return dialog
  }

  it('sends the new password for that user and closes', async () => {
    const sent = stub(() => new Response(null, { status: 204 }))
    renderInQueryClient(<ResetPassword user={TARGET} myEmail="me@example.com" />)

    await fillAndSubmit()

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(sent[0]).toEqual({
      method: 'POST',
      path: '/api/users/pw%40example.com/password',
      body: { password: 'another long passphrase' },
    })
  })

  it('shows the server message and keeps the dialog open', async () => {
    stub(() => error(404, 'No user has this email. Check the email in the Users list.'))
    renderInQueryClient(<ResetPassword user={TARGET} myEmail="me@example.com" />)

    const dialog = await fillAndSubmit()

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'No user has this email. Check the email in the Users list.',
    )
    expect(dialog).toBeInTheDocument()
  })
  it('shows the dialog in Korean', async () => {
    renderInQueryClient(<ResetPassword user={TARGET} myEmail="me@example.com" />)

    await userEvent.click(screen.getByRole('button', { name: 'Reset password: Pw' }))
    const dialog = await screen.findByRole('dialog')

    expect(dialog).toHaveTextContent('비밀번호를 변경하면 사용자는 모든 기기에서 로그아웃됩니다.')
    expect(within(dialog).getByLabelText('New password')).toBeInTheDocument()
    expect(within(dialog).getByText('12자 이상 128자 이하로 설정해주세요.')).toBeInTheDocument()
  })

  it('keeps the English text on the English screen', async () => {
    await i18n.changeLanguage('en')
    renderInQueryClient(<ResetPassword user={TARGET} myEmail="me@example.com" />)

    await userEvent.click(screen.getByRole('button', { name: 'Reset password of Pw' }))
    const dialog = await screen.findByRole('dialog')

    expect(dialog).toHaveTextContent('Changing the password signs the user out on all devices.')
    expect(within(dialog).getByLabelText('New password')).toBeInTheDocument()
    expect(within(dialog).getByText('Use 12 to 128 characters.')).toBeInTheDocument()
  })
})
