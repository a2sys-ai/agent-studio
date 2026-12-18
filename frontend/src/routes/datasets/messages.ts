import { ApiError } from '@/api/client'
import i18n from '@/i18n'

export const setsFailedMessage = () => i18n.t('datasets.messages.setsFailed')

export const setsFailedNewMessage = () => i18n.t('datasets.messages.setsFailedNew')

/** Why the server rejected the name, shown under the name field. */
export function nameRejection(error: Error): string | null {
  if (!(error instanceof ApiError)) return null
  if (error.code === 'task_set_name_taken') return i18n.t('datasets.messages.nameTaken')
  if (error.status === 422) return i18n.t('datasets.messages.nameInvalid')
  return null
}

/**
 * Failure of save or publish toggles. A conflict shows why the server refused it, since the user
 * can act on it (a locked, archived or referenced taskset). Any other failure, such as a schema
 * mismatch, a missing route, a 5xx or a network failure, is a cause the user cannot fix, so it
 * suggests retrying or asking for help.
 */
export function actionFailure(message: string, error: Error): string {
  if (error instanceof ApiError && error.status === 403)
    return i18n.t('datasets.messages.adminOnly')
  if (error instanceof ApiError && error.status === 401)
    return i18n.t('datasets.messages.sessionExpired')
  if (error instanceof ApiError && error.code === 'task_set_locked')
    return i18n.t('datasets.messages.taskSetLocked')
  if (error instanceof ApiError && error.code === 'version_not_found')
    return i18n.t('datasets.messages.versionNotFound')
  if (error instanceof ApiError && error.status === 409 && error.code !== 'unexpected_response')
    return error.message
  return message
}

export const publishFailure = (error: Error) =>
  actionFailure(i18n.t('datasets.messages.publishFailed'), error)

export function taskSetFailure(message: string, error: Error): string {
  if (error instanceof ApiError && error.status === 404)
    return i18n.t('datasets.messages.taskSetMissing')
  return actionFailure(message, error)
}

export function pinFailure(error: Error, hub: boolean, version: string): string {
  if (hub && error instanceof ApiError && error.status === 422 && !version.startsWith('sha256:'))
    return i18n.t('datasets.messages.versionDigestOnly')
  return actionFailure(i18n.t('datasets.messages.pinVersionFailed'), error)
}
