import { describe, expect, it } from 'vitest'

import { userLabel } from '@/lib/userLabel'

const GITHUB = '298545363@users.noreply.github.com'
const NAMES = new Map([[GITHUB, 'octocat']])

describe('userLabel', () => {
  it('shows a GitHub user by login instead of the numeric email', () => {
    expect(userLabel(GITHUB, NAMES)).toBe('@octocat')
    expect(userLabel(GITHUB, NAMES, { short: true })).toBe('@octocat')
  })

  it('shows a user without a login by email, or the part before @ in a narrow column', () => {
    expect(userLabel('user@example.com', NAMES)).toBe('user@example.com')
    expect(userLabel('user@example.com', NAMES, { short: true })).toBe('user')
  })

  it('keeps the email until the logins arrive', () => {
    expect(userLabel(GITHUB, undefined)).toBe(GITHUB)
  })

  it('says me for the signed-in user before anything else', () => {
    expect(userLabel(GITHUB, NAMES, { me: GITHUB })).toBe('me')
    expect(userLabel('user@example.com', NAMES, { me: GITHUB, short: true })).toBe('user')
  })
})
