import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, ApiError, errorText } from '@/api/client'
import type { components } from '@/api/generated'
import type { User } from '@/api/queries/users'

type Body<T extends keyof components['schemas']> = components['schemas'][T]

export const PASSWORD_STATE_KEY = ['password-state'] as const

export function usePasswordState() {
  return useQuery({
    queryKey: PASSWORD_STATE_KEY,
    queryFn: async () => {
      const { data } = await api.GET('/api/auth/password')
      return data ?? null
    },
  })
}

export function useChangePassword() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: Body<'PasswordChange'>) => {
      await api.POST('/api/auth/password', { body })
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: PASSWORD_STATE_KEY }),
  })
}

export function useCreateUser() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: Body<'UserCreate'>): Promise<User> => {
      const { data } = await api.POST('/api/users', { body })
      return data as User
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['users'] }),
  })
}

export function useResetPassword() {
  return useMutation({
    mutationFn: async ({ email, password }: { email: string; password: string }) => {
      await api.POST('/api/users/{email}/password', {
        params: { path: { email } },
        body: { password },
      })
    },
  })
}

export function fieldErrors(error: unknown): Record<string, string> {
  if (!(error instanceof ApiError) || error.status !== 422 || !Array.isArray(error.detail))
    return {}
  const found: Record<string, string> = {}
  for (const item of error.detail as {
    loc?: unknown[]
    msg?: string
    type?: string
    ctx?: Record<string, unknown>
  }[]) {
    const field = item.loc?.[1]
    if (typeof field === 'string' && item.msg && !(field in found)) {
      // The server sets the item's type to its error code, so the field's text comes from it.
      found[field] = item.type ? errorText(item.type, item.msg, item.ctx) : item.msg
    }
  }
  return found
}
