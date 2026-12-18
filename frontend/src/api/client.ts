import createClient, { type Middleware } from 'openapi-fetch'

import type { paths } from '@/api/generated'
import i18n from '@/i18n'

/** JSON error body the API returns for 4xx and 5xx. */
type ErrorBody = {
  code: string
  message: string
  request_id: string
  /**
   * Present only on rejections that the screen renders per item; its shape depends on the route.
   */
  detail?: unknown
  /** Values inside the server's sentence, filled into the language file's text for the code. */
  params?: Record<string, unknown>
}

export const REQUEST_ID_HEADER = 'X-Request-Id'

/** `sign_in_refused` reads `common.apiError.signInRefused`. */
function apiErrorKey(code: string): string {
  return `common.apiError.${code.replace(/_([a-z0-9])/g, (_, next: string) => next.toUpperCase())}`
}

/** True when the language files have their own text for this server error code. */
export function hasErrorText(code: string): boolean {
  return i18n.exists(apiErrorKey(code))
}

/**
 * Screen text for a server error code: the language file's text when it has one, otherwise the
 * server's own sentence, so a code the language files do not know yet still reads.
 */
export function errorText(
  code: string,
  serverMessage: string,
  params?: Record<string, unknown>,
): string {
  const key = apiErrorKey(code)
  if (!i18n.exists(key)) return serverMessage
  // A value the text needs but the response lacks (an older server) would leave a gap.
  const template = i18n.t(key, { skipInterpolation: true })
  const needed = [...template.matchAll(/\{\{(\w+)\}\}/g)].map((match) => match[1])
  if (needed.some((name) => params?.[name] == null)) return serverMessage
  return i18n.t(key, params ?? {})
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  /** Key for matching server logs; screens show it to the user. */
  readonly requestId: string
  readonly detail: unknown

  constructor(status: number, body: ErrorBody) {
    super(errorText(body.code, body.message, body.params))
    this.name = 'ApiError'
    this.status = status
    this.code = body.code
    this.requestId = body.request_id
    this.detail = body.detail
  }
}

function isErrorBody(value: unknown): value is ErrorBody {
  if (typeof value !== 'object' || value === null) return false
  const body = value as Record<string, unknown>
  return typeof body.code === 'string' && typeof body.message === 'string'
}

async function toApiError(request: Request, response: Response): Promise<ApiError> {
  // A proxy or load balancer can answer with a non-JSON body; wrap that in the same error too.
  const body = await response.json().catch(() => null)
  const requestId = request.headers.get(REQUEST_ID_HEADER) ?? ''

  if (isErrorBody(body)) {
    return new ApiError(response.status, { ...body, request_id: body.request_id || requestId })
  }
  return new ApiError(response.status, {
    code: 'unexpected_response',
    message: `${response.status} ${response.statusText}`.trim(),
    request_id: requestId,
  })
}

export function newRequestId(): string {
  // randomUUID exists only in secure contexts, so plain http falls back to a weaker random id.
  // Fork also uses this as its idempotency key, so do not make the fallback weaker than this.
  return (
    globalThis.crypto?.randomUUID?.() ??
    `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
  )
}

const middleware: Middleware = {
  onRequest({ request }) {
    // Set on the client so the screen has an id even when the request never reaches the server.
    if (!request.headers.has(REQUEST_ID_HEADER)) {
      request.headers.set(REQUEST_ID_HEADER, newRequestId())
    }
    return request
  },

  async onResponse({ request, response }) {
    // Turn failures into exceptions here so each screen does not have to inspect the response.
    if (!response.ok) throw await toApiError(request, response)
    return response
  },
}

/**
 * Download one file and have the browser save it.
 * It uses the same request id and error handling as the middleware.
 */
export async function downloadFile(
  path: string,
  options: { fetch?: typeof globalThis.fetch; body?: unknown } = {},
): Promise<void> {
  // A body is sent as JSON with POST, for requests too large for a query string.
  const post =
    options.body === undefined ? {} : { method: 'POST', body: JSON.stringify(options.body) }
  const request = new Request(new URL(path, window.location.origin), {
    headers: {
      [REQUEST_ID_HEADER]: newRequestId(),
      ...(options.body === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    ...post,
  })
  const response = await (options.fetch ?? globalThis.fetch)(request)
  if (!response.ok) throw await toApiError(request, response)
  saveBlob(await response.blob(), filenameOf(response))
}

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  // Without revoking, the blob (often tens of MB) stays until the tab closes.
  // click() only schedules the download; revoking in the same tick can leave an empty file.
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

/**
 * File name chosen by the server, RFC 5987 encoded because it may contain non-ASCII characters.
 */
function filenameOf(response: Response): string {
  const disposition = response.headers.get('content-disposition') ?? ''
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition)
  return encoded ? decodeURIComponent(encoded[1]) : 'download'
}

/**
 * The SPA and the API are served from the same origin.
 * The origin is prepended because Request only accepts absolute URLs.
 */
export const api = createClient<paths>({
  baseUrl: window.location.origin,
  // Look up globalThis.fetch per call; otherwise openapi-fetch keeps the fetch it was created with.
  fetch: (request) => globalThis.fetch(request),
})
api.use(middleware)
