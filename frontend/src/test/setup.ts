import '@testing-library/jest-dom/vitest'

import { configure } from '@testing-library/react'
import { afterEach, beforeEach, vi } from 'vitest'

import { toast } from '@/components/ui/toast'
import i18n from '@/i18n'

// The default 1 second is too short for findBy and waitFor on CI. The wait limit is set here only.
configure({ asyncUtilTimeout: 8000 })

/**
 * jsdom does not implement the browser API radix Select uses, so it is filled in here; without
 * it, opening a dropdown throws TypeError. vi.stubGlobal is not used because unstubAllGlobals in
 * afterEach below would remove it after every test.
 */
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}

globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver

Element.prototype.scrollIntoView = Element.prototype.scrollIntoView ?? (() => {})
Element.prototype.hasPointerCapture = Element.prototype.hasPointerCapture ?? (() => false)
Element.prototype.setPointerCapture = Element.prototype.setPointerCapture ?? (() => {})
Element.prototype.releasePointerCapture = Element.prototype.releasePointerCapture ?? (() => {})

/**
 * Every screen is behind sign-in, so the default is signed in to avoid mimicking /api/auth/me in
 * every test. Tests of authentication itself override this stub.
 */
export const SIGNED_IN_ME = {
  email: 'user@example.com',
  name: 'User',
  picture_url: null,
  role: 'member',
  demo: false,
  signed_in_with: 'google',
} as const

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
      // Before the /api/auth/me check: that prefix also matches /api/auth/methods.
      if (url.includes('/api/auth/methods')) return json({ methods: ['google', 'github'] })
      if (url.includes('/api/auth/me')) return json(SIGNED_IN_ME)
      if (url.includes('/api/auth/logout')) return new Response(null, { status: 204 })
      if (url.includes('/api/users/account-names')) return json([])
      // Block everything else explicitly; unknown requests from a test must surface.
      throw new Error(`stub 되지 않은 요청: ${url}`)
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

/**
 * sonner keeps unclosed toasts in a module global and redraws them on newly mounted Toasters.
 * Unclosed, a previous test's toasts pile up on the next test's screen and findBy times out on
 * slow CI. Closing them here instead of in afterEach does not depend on the order with cleanup,
 * and also closes toasts that appear late after cleanup.
 */
beforeEach(() => {
  toast.dismiss()
})

/**
 * Screen tests find elements by their Korean text, so they run in Korean whatever the default
 * language is.
 */
beforeEach(async () => {
  await i18n.changeLanguage('ko')
})
