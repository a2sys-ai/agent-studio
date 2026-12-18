import { QueryClient } from '@tanstack/react-query'

import { ApiError } from '@/api/client'

function shouldRetry(failureCount: number, error: Error): boolean {
  // A 4xx gives the same answer on retry; retry only 5xx and network errors, up to twice.
  if (error instanceof ApiError && error.status < 500) return false
  // GitHub's hourly limit stays used up for the retries too, and they would only delay the reason.
  if (error instanceof ApiError && error.code === 'github_rate_limited_without_token') return false
  return failureCount < 2
}

export function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retry: shouldRetry,
      },
    },
  })
}
