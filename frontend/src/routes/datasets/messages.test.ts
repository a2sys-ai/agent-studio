import { describe, expect, it } from 'vitest'

import { ApiError } from '@/api/client'
import i18n from '@/i18n'
import en from '@/locales/en/datasets.json'
import ko from '@/locales/ko/datasets.json'
import { actionFailure } from '@/routes/datasets/messages'

const FALLBACK = 'Could not save. Try again in a moment.'

function apiError(status: number, code: string, message: string) {
  return new ApiError(status, { code, message, request_id: 'req-1' })
}

describe('actionFailure', () => {
  it('tells a member that only admins can change it on 403', () => {
    const error = apiError(403, 'forbidden', 'Only dataset admins can change this.')

    expect(actionFailure(FALLBACK, error)).toBe(ko.messages.adminOnly)
  })

  it('suggests retrying on 500, which the user cannot fix', () => {
    const error = apiError(500, 'internal_error', 'The request could not be processed.')

    expect(actionFailure(FALLBACK, error)).toBe(FALLBACK)
  })

  it('suggests retrying when the request never reached the server', () => {
    expect(actionFailure(FALLBACK, new TypeError('Failed to fetch'))).toBe(FALLBACK)
  })

  it('says the version was not found, in the chosen language', async () => {
    const error = apiError(
      422,
      'version_not_found',
      'That version was not found. Check the version and try again.',
    )

    expect(actionFailure(FALLBACK, error)).toBe(ko.messages.versionNotFound)
    await i18n.changeLanguage('en')
    expect(actionFailure(FALLBACK, error)).toBe(en.messages.versionNotFound)
  })

  it.each([
    [422, 'validation_failed', 'The request does not match the schema.'],
    [404, 'not_found', 'Not Found'],
  ])(
    'suggests retrying on a %i the user cannot act on, instead of its English text',
    (status, code, message) => {
      expect(actionFailure(FALLBACK, apiError(status, code, message))).toBe(FALLBACK)
    },
  )

  it('shows why the server refused a conflict', () => {
    const error = apiError(409, 'conflict', 'That taskset is archived, so it cannot be published.')

    expect(actionFailure(FALLBACK, error)).toBe(
      'That taskset is archived, so it cannot be published.',
    )
  })

  it('shows the text of a conflict that has its own code', async () => {
    await i18n.changeLanguage('ko')
    const error = apiError(
      409,
      'task_set_archived',
      'An archived taskset cannot be published. Unarchive it, then publish.',
    )

    expect(actionFailure(FALLBACK, error)).toBe(
      '보관된 taskset은 공개할 수 없습니다. 보관을 해제한 뒤 공개하세요.',
    )
  })

  it("suggests retrying on a proxy's 409 that carries only a status line", () => {
    const error = apiError(409, 'unexpected_response', '409 Conflict')

    expect(actionFailure(FALLBACK, error)).toBe(FALLBACK)
  })

  it("suggests retrying on a proxy's 4xx that carries only a status line", () => {
    const error = apiError(413, 'unexpected_response', '413 Payload Too Large')

    expect(actionFailure(FALLBACK, error)).toBe(FALLBACK)
  })
})
