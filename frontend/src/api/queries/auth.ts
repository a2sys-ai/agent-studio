import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, ApiError } from '@/api/client'
import type { components } from '@/api/generated'

export type UserProfile = components['schemas']['UserProfile']
export type SignInMethod = components['schemas']['AuthMethods']['methods'][number]

export const ME_KEY = ['me'] as const

/**
 * The signed-in user, or null when signed out.
 * 401 is not treated as an error, so signed-out screens get no retries or error state.
 */
export function useMe() {
  return useQuery({
    queryKey: ME_KEY,
    queryFn: async (): Promise<UserProfile | null> => {
      try {
        const { data } = await api.GET('/api/auth/me')
        return data ?? null
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return null
        throw error
      }
    },
    retry: false,
    // A session can end on the server while the screen looks signed in, so check on focus.
    refetchOnWindowFocus: true,
  })
}

type AuthMethods = components['schemas']['AuthMethods']

export const AUTH_METHODS_KEY = ['auth-methods'] as const

const authMethodsQuery = {
  queryKey: AUTH_METHODS_KEY,
  queryFn: async (): Promise<AuthMethods | null> => {
    const { data } = await api.GET('/api/auth/methods')
    return data ?? null
  },
  staleTime: Infinity,
}

/** Sign-in methods this install has turned on. Asked before sign-in, so it needs no session. */
export function useAuthMethods() {
  return useQuery({
    ...authMethodsQuery,
    select: (data): SignInMethod[] => data?.methods ?? [],
  })
}

/** Methods that let a visitor create their own account, read from the same response. */
export function useSignUpMethods() {
  return useQuery({
    ...authMethodsQuery,
    select: (data): SignInMethod[] => data?.signup_methods ?? [],
  })
}

export function useLogout() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async () => {
      await api.POST('/api/auth/logout')
    },
    onSuccess: () => {
      // The server cleared the cookie, so mark the user signed out now and let the guard redirect.
      queryClient.setQueryData(ME_KEY, null)
    },
  })
}
