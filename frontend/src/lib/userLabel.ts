import { useAccountNames, type AccountNames } from '@/api/queries/users'

export type UserLabelOptions = {
  /** The signed-in user's email. That user is shown as `me`. */
  me?: string
  /** Shows a user without a login by the part of the email before @. For narrow columns. */
  short?: boolean
}

/**
 * A user name people recognize. A GitHub user's email is built from the numeric id, so it shows
 * `@login`; without a login (Google, or a login not received yet) it shows the email. Stored
 * values stay emails.
 */
export function userLabel(
  email: string,
  names: AccountNames | undefined,
  { me, short }: UserLabelOptions = {},
): string {
  if (me !== undefined && email === me) return 'me'
  const login = names?.get(email)
  if (login) return `@${login}`
  return short ? email.split('@')[0] : email
}

/** `userLabel` for places that need a string (list options, inside a sentence). */
export function useUserLabel() {
  const { data: names } = useAccountNames()
  return (email: string, options?: UserLabelOptions) => userLabel(email, names, options)
}
