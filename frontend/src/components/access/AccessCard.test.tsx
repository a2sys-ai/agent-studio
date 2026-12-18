import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AccessCard, type AccessHints } from '@/components/access/AccessCard'
import { DISABLED_REASON } from '@/lib/access'
import { json } from '@/test/agents'
import { createTestQueryClient } from '@/test/queryClient'
import { tr } from '@/test/tr'

const HINTS: AccessHints = {
  noun: 'workflow',
  private: 'Private 설명',
  public: 'Public 설명',
  editors: 'Editors 설명',
}
const IDLE = { pending: false, reset: () => {} }
const SUBJECT = {
  owner_email: 'user@example.com',
  visibility: 'private' as const,
  editors: [{ email: 'other@example.com', name: 'Other', added_at: '2026-11-01T00:00:00' }],
}
const FOUND = {
  items: [
    { email: 'third@example.com', name: 'Third', role: 'member' },
    { email: 'other@example.com', name: 'Other', role: 'member' },
    { email: 'reader@example.com', name: 'Reader', role: 'viewer' },
  ],
  total: 11,
}

function renderCard(
  over: Partial<Parameters<typeof AccessCard>[0]> = {},
  accountNames: { email: string; account_name: string }[] = [],
) {
  const onVisibility = vi.fn()
  const onEditors = vi.fn()
  const asked: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input)
      if (url.includes('/api/users/account-names')) return json(accountNames)
      asked.push(url)
      return json(FOUND)
    }),
  )
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <AccessCard
        subject={SUBJECT}
        manage
        hints={HINTS}
        visibility={IDLE}
        editors={IDLE}
        onVisibility={onVisibility}
        onEditors={onEditors}
        {...over}
      />
    </QueryClientProvider>,
  )
  return { onVisibility, onEditors, asked }
}

afterEach(() => vi.unstubAllGlobals())

describe('AccessCard', () => {
  it('searches from two characters and adds the picked user to the whole list', async () => {
    const { onEditors, asked } = renderCard()
    const search = screen.getByRole('combobox', { name: 'Add editor' })

    await userEvent.type(search, 't')
    expect(await screen.findByText(tr('common.userSearch.tooShort'))).toBeInTheDocument()
    expect(asked).toEqual([])

    await userEvent.type(search, 'h')
    await userEvent.click(await screen.findByRole('option', { name: /Third/ }))

    expect(asked[0]).toContain('/api/users/search?q=th')
    expect(onEditors).toHaveBeenCalledWith(['other@example.com', 'third@example.com'])
    expect(search).toHaveValue('')
  })

  it('says how many matched and why a user cannot be picked', async () => {
    renderCard()
    await userEvent.type(screen.getByRole('combobox', { name: 'Add editor' }), 'er')

    const reader = await screen.findByRole('option', { name: /Reader/ })
    expect(reader).toHaveAttribute('aria-disabled', 'true')
    expect(reader).toHaveTextContent(tr('common.editorsField.blockedViewer'))
    expect(screen.getByRole('option', { name: /Other/ })).toHaveTextContent(
      tr('common.editorsField.blockedAdded'),
    )
    expect(
      screen.getByText(
        `${tr('common.userSearch.matched', { count: 11 })} · ${tr('common.userSearch.shownOnly', { count: 3 })}`,
      ),
    ).toBeInTheDocument()
  })

  it('removes an editor only after a second click', async () => {
    const { onEditors } = renderCard()
    const row = screen.getByRole('row', { name: /other@example.com/ })

    await userEvent.click(within(row).getByRole('button', { name: 'Remove other@example.com' }))
    expect(onEditors).not.toHaveBeenCalled()
    await userEvent.click(
      within(row).getByRole('button', { name: 'Confirm remove other@example.com' }),
    )

    expect(onEditors).toHaveBeenCalledWith([])
  })

  it('asks before changing Access and shows the warning for Private', async () => {
    const { onVisibility } = renderCard({
      subject: { ...SUBJECT, visibility: 'public' },
      privateWarning: '스케줄 2개가 실패합니다.',
    })

    await userEvent.click(screen.getByRole('radio', { name: 'Private' }))
    const dialog = await screen.findByRole('dialog', { name: 'Make this workflow private?' })
    expect(dialog).toHaveTextContent('스케줄 2개가 실패합니다.')
    expect(onVisibility).not.toHaveBeenCalled()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Make private' }))

    expect(onVisibility).toHaveBeenCalledWith('private')
  })

  it('shows the list and who to ask to someone who cannot manage access', () => {
    renderCard({ manage: false })

    expect(screen.getByRole('table', { name: 'Editors' })).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Add editor' })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: 'Public' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Remove/ })).not.toBeInTheDocument()
    expect(screen.getByText(DISABLED_REASON.manage_access!)).toBeInTheDocument()
  })

  it('shows GitHub users by login and the stored email on hover', async () => {
    const owner = '298545363@users.noreply.github.com'
    const editor = '1@users.noreply.github.com'
    renderCard(
      {
        subject: {
          ...SUBJECT,
          owner_email: owner,
          editors: [
            { email: editor, name: 'Hubot', added_at: '2026-11-01T00:00:00' },
            ...SUBJECT.editors,
          ],
        },
      },
      [
        { email: owner, account_name: 'octocat' },
        { email: editor, account_name: 'hubot' },
      ],
    )

    expect(await screen.findByText('@octocat')).toHaveAttribute('title', owner)
    const table = screen.getByRole('table', { name: 'Editors' })
    expect(within(table).getByRole('columnheader', { name: 'Account' })).toBeInTheDocument()
    expect(within(table).getByText('@hubot')).toHaveAttribute('title', editor)
    expect(within(table).getByText('other@example.com')).toHaveAttribute(
      'title',
      'other@example.com',
    )
    expect(screen.queryByText(owner)).not.toBeInTheDocument()
  })

  it('turns the controls off and says why while something else blocks the change', () => {
    renderCard({ blockedReason: '저장하지 않은 변경을 먼저 저장하세요.' })

    expect(screen.getByRole('radio', { name: 'Public' })).toBeDisabled()
    expect(screen.queryByRole('combobox', { name: 'Add editor' })).not.toBeInTheDocument()
    expect(screen.getByText('저장하지 않은 변경을 먼저 저장하세요.')).toBeInTheDocument()
  })
})
