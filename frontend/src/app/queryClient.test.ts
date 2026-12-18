import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import { createQueryClient } from '@/app/queryClient'

describe('createQueryClient', () => {
  it('does not ask again after GitHub limited a server without a token', async () => {
    const limited = new ApiError(502, {
      code: 'github_rate_limited_without_token',
      message: 'limited',
      request_id: 'r-1',
    })
    const queryFn = vi.fn().mockRejectedValue(limited)

    await expect(createQueryClient().fetchQuery({ queryKey: ['tasks'], queryFn })).rejects.toBe(
      limited,
    )
    expect(queryFn).toHaveBeenCalledTimes(1)
  })
})
