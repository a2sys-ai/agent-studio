import { useQuery } from '@tanstack/react-query'

import { api } from '@/api/client'
import type { components } from '@/api/generated'

export type Health = components['schemas']['Health']

/** 떠 있는 image 의 판. production 은 릴리스 버전, 그 밖은 commit 이고 박히지 않았으면 unknown 이다. */
export function useHealth() {
  return useQuery({
    queryKey: ['healthz'],
    queryFn: async () => {
      const { data } = await api.GET('/healthz')
      return data
    },
    // 배포된 값이라 화면이 살아 있는 동안 바뀌지 않는다.
    staleTime: Infinity,
  })
}
