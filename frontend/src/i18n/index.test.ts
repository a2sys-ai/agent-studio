import { afterEach, describe, expect, it, vi } from 'vitest'

import i18n, { initialLanguage, setLanguage } from '.'
import { DEFAULT_LANGUAGE } from './defaultLanguage'

afterEach(() => {
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('initialLanguage', () => {
  it('uses the stored language', () => {
    localStorage.setItem('studio-language', 'ko')
    expect(initialLanguage()).toBe('ko')
  })

  it('falls back to the default language when nothing is stored', () => {
    expect(initialLanguage()).toBe(DEFAULT_LANGUAGE)
  })

  it('ignores a stored language the app does not offer', () => {
    localStorage.setItem('studio-language', 'fr')
    expect(initialLanguage()).toBe(DEFAULT_LANGUAGE)
  })

  it('falls back to the default language when storage is blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    expect(initialLanguage()).toBe(DEFAULT_LANGUAGE)
  })
})

describe('starting the app', () => {
  it('starts in the stored language after a reload', async () => {
    localStorage.setItem('studio-language', 'ko')
    await i18n.changeLanguage('en')

    vi.resetModules()
    const { default: reloaded } = await import('.')

    expect(reloaded.language).toBe('ko')
    expect(document.documentElement.lang).toBe('ko')
  })
})

describe('setLanguage', () => {
  it('switches the language, stores it and sets the page language', async () => {
    setLanguage('en')
    await vi.waitFor(() => expect(i18n.language).toBe('en'))
    expect(localStorage.getItem('studio-language')).toBe('en')
    expect(document.documentElement.lang).toBe('en')
  })

  it('still switches when storage is blocked', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    setLanguage('en')
    await vi.waitFor(() => expect(i18n.language).toBe('en'))
  })
})

describe('test setup', () => {
  it('runs screen tests in Korean', () => {
    expect(i18n.language).toBe('ko')
    expect(document.documentElement.lang).toBe('ko')
  })
})
