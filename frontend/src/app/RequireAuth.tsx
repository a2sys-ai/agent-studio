import type { ReactElement } from 'react'
import { Navigate } from 'react-router'

import { useMe } from '@/api/queries/auth'
import { LOGIN_PATH } from '@/app/screens'
import { Skeleton } from '@/components/Skeleton'

/**
 * Redirect to sign-in when not signed in, showing a placeholder until the check ends.
 * Rendering earlier would flash protected content and fail with 401s.
 */
export function RequireAuth({ children }: { children: ReactElement }) {
  const { data: me, isPending, isError, error } = useMe()

  if (isPending) return <Skeleton className="m-6 h-8 w-48" />
  // Reading a 500 or network failure as signed out would loop back here after sign-in.
  // Throw it to the route's errorElement (RouteError) instead.
  if (isError) throw error
  if (!me) return <Navigate to={LOGIN_PATH} replace />
  return children
}
