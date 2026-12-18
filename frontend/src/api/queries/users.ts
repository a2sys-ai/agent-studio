import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'
import { ME_KEY } from '@/api/queries/auth'

export type UserMatch = components['schemas']['UserMatch']
export type UserSearchResult = components['schemas']['UserSearchResult']
export type User = components['schemas']['UserRead']
export type UserUpdate = components['schemas']['UserUpdate']

/** GitHub logins by email. Users without a login (Google) are not in it. */
export type AccountNames = Map<string, string>

const USERS_KEY = ['users', 'list'] as const

/** The server needs at least two characters (`search_users` in `api/users.py`). */
export const SEARCH_MIN = 2

export function useUserSearch(query: string) {
  const q = query.trim()
  return useQuery({
    queryKey: ['users', 'search', q.toLowerCase()],
    queryFn: async (): Promise<UserSearchResult> => {
      const { data } = await api.GET('/api/users/search', { params: { query: { q } } })
      return data as UserSearchResult
    },
    enabled: q.length >= SEARCH_MIN,
    // Keep the previous results while typing so the list does not flicker.
    placeholderData: keepPreviousData,
  })
}

/** GitHub logins that screens show instead of emails. They change only at sign-in, so they are not reread often. */
export function useAccountNames() {
  return useQuery({
    queryKey: ['users', 'account-names'],
    queryFn: async (): Promise<AccountNames> => {
      const { data } = await api.GET('/api/users/account-names')
      return new Map((data ?? []).map((row) => [row.email, row.account_name]))
    },
    staleTime: 5 * 60_000,
  })
}

export function useUsers() {
  return useQuery({
    queryKey: USERS_KEY,
    queryFn: async (): Promise<User[]> => {
      const { data } = await api.GET('/api/users')
      return data ?? []
    },
  })
}

export function useUpdateUser() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ email, patch }: { email: string; patch: UserUpdate }): Promise<User> => {
      const { data } = await api.PATCH('/api/users/{email}', {
        params: { path: { email } },
        body: patch,
      })
      return data as User
    },
    // The signed-in user's own role may have changed, so refetch it too.
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: USERS_KEY })
      void queryClient.invalidateQueries({ queryKey: ME_KEY })
    },
  })
}

/** Deletes the account, its API keys and tokens. What the user created stays. */
export function useDeleteUser() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (email: string): Promise<void> => {
      await api.DELETE('/api/users/{email}', { params: { path: { email } } })
    },
    // Also after a refusal: a 404 means the list on screen is stale. Search results and GitHub
    // logins may name the deleted user too.
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ['users'] }),
  })
}
