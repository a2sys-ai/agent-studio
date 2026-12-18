import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

/**
 * The user's own API key, one per provider.
 * The key is write-only, so the server returns only a hint of its last four characters.
 */
export type ApiKey = components['schemas']['ApiKeyRead']
export type ApiKeyUpsert = components['schemas']['ApiKeyUpsert']

export const API_KEYS_KEY = ['api-keys'] as const

/**
 * Providers with a known endpoint; any other provider needs a Base URL.
 * Mirrors DEFAULT_BASE_URLS in backend providers/llm/openai_compatible.py; change both together.
 */
export const KNOWN_ENDPOINTS: Record<string, string> = {
  anthropic: 'https://api.anthropic.com',
  openai: 'https://api.openai.com',
  openrouter: 'https://openrouter.ai/api',
}

export function useApiKeys() {
  return useQuery({
    queryKey: API_KEYS_KEY,
    queryFn: async (): Promise<ApiKey[]> => {
      const { data } = await api.GET('/api/me/api-keys')
      return data ?? []
    },
  })
}

export function useUpsertApiKey(provider: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (payload: ApiKeyUpsert): Promise<ApiKey> => {
      const { data } = await api.PUT('/api/me/api-keys/{provider}', {
        params: { path: { provider } },
        body: payload,
      })
      // The onResponse middleware throws on errors, so the body is present here.
      return data as ApiKey
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: API_KEYS_KEY })
    },
  })
}

export function useDeleteApiKey(provider: string) {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (): Promise<void> => {
      await api.DELETE('/api/me/api-keys/{provider}', {
        params: { path: { provider } },
      })
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: API_KEYS_KEY })
    },
  })
}

export type ApiKeyCheckStatus = components['schemas']['ApiKeyCheckRead']['status']

/**
 * Whether this provider URL accepts the runtime's API format (Anthropic Messages or Responses).
 * The server sends an empty body to check the route without calling a model.
 */
export function useApiKeyCheck(provider: string, runtime: 'claude' | 'codex') {
  return useQuery({
    queryKey: [...API_KEYS_KEY, provider, 'check', runtime],
    enabled: provider !== '',
    staleTime: Infinity,
    queryFn: async (): Promise<ApiKeyCheckStatus> => {
      const { data } = await api.POST('/api/me/api-keys/{provider}/check', {
        params: { path: { provider } },
        body: { runtime },
      })
      return data?.status ?? 'unknown'
    },
  })
}
