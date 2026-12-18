import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

export type InboxRead = components['schemas']['InboxRead']
export type InboxItem = components['schemas']['InboxItemRead']
export type InboxStatus = InboxItem['status']

export const INBOX_KEY = ['inbox'] as const

export function useInbox() {
  return useQuery({
    queryKey: INBOX_KEY,
    queryFn: async (): Promise<InboxRead> => {
      const { data } = await api.GET('/api/me/inbox')
      return data ?? { items: [], unread: 0 }
    },
    refetchInterval: 60_000,
  })
}

export function useMarkInboxSeen() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (): Promise<void> => {
      await api.POST('/api/me/inbox/seen')
    },
    onSuccess: () => {
      queryClient.setQueryData<InboxRead>(INBOX_KEY, (old) => old && { ...old, unread: 0 })
    },
  })
}
