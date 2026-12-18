import { useUserLabel, type UserLabelOptions } from '@/lib/userLabel'

/** One user. Hovering shows the full stored email. */
export function UserName({ email, ...options }: { email: string } & UserLabelOptions) {
  const label = useUserLabel()
  return <span title={email}>{label(email, options)}</span>
}
