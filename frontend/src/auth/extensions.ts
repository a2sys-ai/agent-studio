import type { ComponentType } from 'react'

import type { SignInMethod } from '@/api/queries/auth'
import type { User } from '@/api/queries/users'
import { AddUser } from '@/auth/password/AddUser'
import { PasswordLogin } from '@/auth/password/PasswordLogin'
import { PasswordSettings } from '@/auth/password/PasswordSettings'
import { PasswordSignUp } from '@/auth/password/PasswordSignUp'
import { ResetPassword } from '@/auth/password/ResetPassword'

export type LoginExtension = { method: SignInMethod; Component: ComponentType }

/** A section of User Settings, shown to people who signed in with `method`. */
export type SettingsExtension = { method: SignInMethod; Component: ComponentType }

export type UsersExtension = {
  method: SignInMethod
  Header: ComponentType
  RowAction: ComponentType<{ user: User; myEmail: string | undefined }>
}

/** This list is the one place that names a method's folder. */
export const loginExtensions: LoginExtension[] = [{ method: 'password', Component: PasswordLogin }]

/** The sign-up form of a method the server lists in `signup_methods`. */
export const signupExtensions: LoginExtension[] = [
  { method: 'password', Component: PasswordSignUp },
]

export const settingsExtensions: SettingsExtension[] = [
  { method: 'password', Component: PasswordSettings },
]

export const usersExtensions: UsersExtension[] = [
  { method: 'password', Header: AddUser, RowAction: ResetPassword },
]

export function enabledIn<T extends { method: SignInMethod }>(
  extensions: T[],
  methods: SignInMethod[] | undefined,
): T[] {
  return extensions.filter((extension) => methods?.includes(extension.method))
}
