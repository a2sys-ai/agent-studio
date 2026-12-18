import { describe, expect, it } from 'vitest'

import { clock } from '@/routes/runs/problem/state'

describe('clock', () => {
  it('rounds once so a minute never shows 60 seconds', () => {
    expect(clock(119.5)).toBe('2m 00s')
    expect(clock(59.5)).toBe('1m 00s')
  })

  it('keeps whole seconds as they are', () => {
    expect(clock(0)).toBe('0s')
    expect(clock(59)).toBe('59s')
    expect(clock(61)).toBe('1m 01s')
  })
})
