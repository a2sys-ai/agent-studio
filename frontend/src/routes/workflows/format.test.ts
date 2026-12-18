import { describe, expect, it } from 'vitest'

import i18n from '@/i18n'
import { dottedDate, elapsedSeconds, loadFailure, relative } from '@/routes/workflows/format'

describe('relative and elapsedSeconds', () => {
  const now = Date.parse('2026-10-15T00:05:00Z')
  it('read a naive server timestamp as UTC', () => {
    expect(relative('2026-10-15T00:00:00', now)).toBe('5m ago')
  })
  it('keep an explicit offset instead of appending Z', () => {
    expect(relative('2026-10-15T00:00:00+00:00', now)).toBe('5m ago')
    expect(elapsedSeconds('2026-10-15T09:00:00+09:00', now)).toBe(300)
  })
})

describe('dottedDate', () => {
  it('writes the local date with dots and zero padding', () => {
    // Noon UTC is the same date from UTC-11 to UTC+11.
    expect(dottedDate('2026-09-02T12:00:00')).toBe('2026.09.02')
  })
})

describe('loadFailure', () => {
  it('follows the language the user picks and adds the reason when there is one', async () => {
    await i18n.changeLanguage('en')
    expect(loadFailure(null)).toBe('Could not load the list')
    expect(loadFailure(new Error('timeout'))).toBe('Could not load the list: timeout')

    await i18n.changeLanguage('ko')
    expect(loadFailure(null)).toBe('목록을 불러오지 못했습니다')
    expect(loadFailure(new Error('timeout'))).toBe('목록을 불러오지 못했습니다: timeout')
  })
})
