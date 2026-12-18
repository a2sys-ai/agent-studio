import { describe, expect, it } from 'vitest'

import i18n from '@/i18n'
import { ago, seconds } from '@/routes/agents/lib/format'

describe('seconds', () => {
  it('1분 아래는 소수 첫째 자리까지다', () => {
    expect(seconds(42)).toBe('42.0s')
  })

  it('1분 이상은 전체 초를 반올림한 뒤 나눈다', () => {
    expect(seconds(185)).toBe('3m 05s')
    expect(seconds(119.6)).toBe('2m 00s')
  })
})

describe('ago', () => {
  const now = Date.parse('2026-10-15T12:00:00Z')

  it('follows the language the user picks, with English plurals', async () => {
    await i18n.changeLanguage('en')
    expect(ago('2026-10-15T11:59:30Z', now)).toBe('Just now')
    expect(ago('2026-10-15T11:59:00Z', now)).toBe('1m ago')
    expect(ago('2026-10-15T11:00:00Z', now)).toBe('1h ago')
    expect(ago('2026-10-15T09:00:00Z', now)).toBe('3h ago')
    expect(ago('2026-10-14T12:00:00Z', now)).toBe('1d ago')
    expect(ago('2026-10-13T12:00:00Z', now)).toBe('2d ago')

    await i18n.changeLanguage('ko')
    expect(ago('2026-10-15T11:59:30Z', now)).toBe('방금')
    expect(ago('2026-10-15T11:59:00Z', now)).toBe('1분 전')
    expect(ago('2026-10-15T09:00:00Z', now)).toBe('3시간 전')
    expect(ago('2026-10-13T12:00:00Z', now)).toBe('2일 전')
  })
})
