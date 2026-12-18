import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'

import { LanguageMenu } from './LanguageMenu'
import { tr } from '@/test/tr'

afterEach(() => {
  localStorage.clear()
})

describe('LanguageMenu', () => {
  it('lists each language by its own name with the current one checked', async () => {
    render(<LanguageMenu />)
    await userEvent.click(
      screen.getByRole('button', {
        name: tr('common.languageMenu.current', { code: 'KO', language: '한국어' }),
      }),
    )

    expect(screen.getByRole('menuitemradio', { name: 'English' })).not.toBeChecked()
    expect(screen.getByRole('menuitemradio', { name: '한국어' })).toBeChecked()
  })

  it('shows the current language on the button without opening the menu', () => {
    render(<LanguageMenu />)
    expect(
      screen.getByRole('button', {
        name: tr('common.languageMenu.current', { code: 'KO', language: '한국어' }),
      }),
    ).toHaveTextContent('KO')
  })

  it('switches to the picked language and keeps it for the next visit', async () => {
    render(<LanguageMenu />)
    await userEvent.click(
      screen.getByRole('button', {
        name: tr('common.languageMenu.current', { code: 'KO', language: '한국어' }),
      }),
    )
    await userEvent.click(screen.getByRole('menuitemradio', { name: 'English' }))

    expect(screen.getByRole('button', { name: 'Language EN (English)' })).toHaveTextContent('EN')
    expect(document.documentElement.lang).toBe('en')
    expect(localStorage.getItem('studio-language')).toBe('en')

    await userEvent.click(screen.getByRole('button', { name: 'Language EN (English)' }))
    expect(screen.getByRole('menuitemradio', { name: 'English' })).toBeChecked()
    expect(screen.getByRole('menuitemradio', { name: '한국어' })).not.toBeChecked()
  })
})
