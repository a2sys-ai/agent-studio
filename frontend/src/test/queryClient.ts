import { createQueryClient } from '@/app/queryClient'

/**
 * A QueryClient with the app's settings but retries off. Tests of error responses go straight to
 * the error state instead of waiting out the app's retry delays (1s, 2s) on the real clock.
 */
export function createTestQueryClient() {
  const client = createQueryClient()
  const defaults = client.getDefaultOptions()
  client.setDefaultOptions({ ...defaults, queries: { ...defaults.queries, retry: false } })
  return client
}
