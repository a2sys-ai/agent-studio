import { ApiError } from '@/api/client'

/**
 * True when the URL id points to nothing: 404, 422 validation_failed, or null (loaded, not found).
 * 403, 5xx and network errors mean it could not be read, so they are false.
 */
export function isMissing(error: Error | null) {
  if (error === null) return true
  if (!(error instanceof ApiError)) return false
  // The server rejects a malformed id with 422 at schema
  // validation; to the user it is the same as a missing id.
  return error.status === 404 || (error.status === 422 && error.code === 'validation_failed')
}
