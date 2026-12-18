import { afterEach, describe, expect, it } from 'vitest'

import { ApiError } from '@/api/client'
import i18n from '@/i18n'
import { tr } from '@/test/tr'

function apiError(code: string, message: string, params?: Record<string, unknown>) {
  return new ApiError(422, { code, message, request_id: 'r1', ...(params ? { params } : {}) })
}

afterEach(async () => {
  await i18n.changeLanguage('ko')
})

describe('ApiError message', () => {
  it('uses the language file text for a code it knows', () => {
    expect(apiError('sign_in_refused', 'Email or password is incorrect.').message).toBe(
      tr('common.apiError.signInRefused'),
    )
  })

  it('fills the values of the server sentence into that text', () => {
    const error = apiError(
      'commit_off_branch',
      'This commit is not on the branch this agent is locked to: main',
      { branch: 'main' },
    )

    expect(error.message).toBe(tr('common.apiError.commitOffBranch', { branch: 'main' }))
    expect(error.message).toContain('main')
  })

  it('shows the server sentence for a code the language files do not have', () => {
    expect(apiError('validation_failed', 'limit out of range').message).toBe('limit out of range')
  })

  it('shows the server sentence when the response lacks a value the text needs', () => {
    const sentence = 'Not enough concurrent trial capacity. At most this many can start now: 2'

    expect(apiError('over_capacity', sentence).message).toBe(sentence)
  })

  it('shows the server sentence when a value the text needs is null', () => {
    const sentence = 'Not enough concurrent trial capacity. At most this many can start now: 0'

    expect(apiError('over_capacity', sentence, { available: null }).message).toBe(sentence)
  })

  it('fills in a value of 0', () => {
    const { message } = apiError('over_capacity', 'x', { available: 0 })

    expect(message).toBe(tr('common.apiError.overCapacity', { available: 0 }))
    expect(message).toMatch(/\b0\b/)
  })

  it('fills in a value that itself has braces', () => {
    const { message } = apiError('commit_off_branch', 'x', { branch: 'release/{{name}}' })

    expect(message).toBe(
      tr('common.apiError.commitOffBranch', { branch: 'BRANCH' }).replace(
        'BRANCH',
        'release/{{name}}',
      ),
    )
    expect(message).toContain('release/{{name}}')
  })

  it('keeps the server sentence word for word on the English screen', async () => {
    await i18n.changeLanguage('en')
    const sentence =
      'This commit is not on main, the branch this agent is locked to. Choose a commit from that branch.'

    expect(apiError('commit_off_branch', sentence, { branch: 'main' }).message).toBe(sentence)
  })

  it('uses the language file text for a permission refusal', () => {
    const error = new ApiError(403, {
      code: 'only_editors_run',
      message: 'Only the owner and Editors can run. Ask the owner.',
      request_id: 'r1',
    })

    expect(error.message).toBe(tr('common.apiError.onlyEditorsRun'))
  })

  it('fills the email of a refused Editor into the text', () => {
    const error = apiError(
      'editor_is_viewer',
      'kim@example.com: A viewer cannot edit. Change their role first.',
      { email: 'kim@example.com' },
    )

    expect(error.message).toBe(tr('common.apiError.editorIsViewer', { email: 'kim@example.com' }))
    expect(error.message).toContain('kim@example.com')
  })

  it('keeps the code, so screens that branch on it still work', () => {
    expect(apiError('over_capacity', 'x', { available: 3 }).code).toBe('over_capacity')
  })
})
