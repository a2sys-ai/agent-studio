import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PasswordSettings } from '@/auth/password/PasswordSettings'
import i18n from '@/i18n'
import { dottedDate } from '@/routes/workflows/format'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'

const CHANGED_AT = '2026-12-01T00:00:00'
const CHANGED_ON = dottedDate(CHANGED_AT)

async function openDialog() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => json({ changed_at: CHANGED_AT })),
  )
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <PasswordSettings />
    </QueryClientProvider>,
  )
  const date = await screen.findByText(CHANGED_ON)
  await userEvent.click(screen.getByRole('button', { name: 'Change password' }))
  return { note: date.parentElement!, dialog: await screen.findByRole('dialog') }
}

afterEach(() => vi.unstubAllGlobals())

describe('Password section', () => {
  it('shows the section and the dialog in Korean', async () => {
    const { note, dialog } = await openDialog()

    expect(note).toHaveTextContent(
      `비밀번호를 변경하면 다른 모든 브라우저에서 로그아웃됩니다. 마지막 변경일은 ${CHANGED_ON}입니다.`,
    )
    expect(dialog).toHaveTextContent(
      '현재 브라우저에서는 로그인 상태가 유지되고, 다른 모든 브라우저에서는 로그아웃됩니다.',
    )
    expect(within(dialog).getByText('12자 이상 128자 이하로 설정해주세요.')).toBeInTheDocument()
  })

  it('keeps the English text on the English screen', async () => {
    await i18n.changeLanguage('en')
    const { note, dialog } = await openDialog()

    expect(note).toHaveTextContent(
      `Changing the password signs this account out of all other browsers. Last changed on ${CHANGED_ON}.`,
    )
    expect(dialog).toHaveTextContent(
      'This browser stays signed in; all other browsers are signed out.',
    )
    expect(within(dialog).getByLabelText('Current password')).toBeInTheDocument()
    expect(within(dialog).getByLabelText('New password')).toBeInTheDocument()
    expect(within(dialog).getByText('Use 12 to 128 characters.')).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
  })
})
