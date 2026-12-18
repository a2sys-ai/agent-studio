import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

/** Token for calling the Studio API as the user; the raw value is only in `ApiTokenCreated`. */
export type ApiToken = components['schemas']['ApiTokenRead']
export type ApiTokenCreate = components['schemas']['ApiTokenCreate']
export type ApiTokenCreated = components['schemas']['ApiTokenCreated']

/** Same as the server limit `MAX_TOKENS` in `services/api_tokens.py`. */
export const MAX_TOKENS = 5

export const API_TOKENS_KEY = ['api-tokens'] as const

export function useApiTokens() {
  return useQuery({
    queryKey: API_TOKENS_KEY,
    queryFn: async (): Promise<ApiToken[]> => {
      const { data } = await api.GET('/api/me/api-tokens')
      return data ?? []
    },
  })
}

export function useCreateApiToken() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: ApiTokenCreate): Promise<ApiTokenCreated> => {
      const { data } = await api.POST('/api/me/api-tokens', { body: payload })
      return data as ApiTokenCreated
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: API_TOKENS_KEY })
    },
  })
}

export function useRevokeApiToken() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (id: string): Promise<void> => {
      await api.DELETE('/api/me/api-tokens/{token_id}', { params: { path: { token_id: id } } })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: API_TOKENS_KEY })
    },
  })
}
