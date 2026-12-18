import type { components } from '@/api/generated'
import type { UserProfile } from '@/api/queries/auth'
import i18n from '@/i18n'

type Me = Pick<UserProfile, 'role'> | null | undefined

export type Action = components['schemas']['Action']

/** `owner` is the old value of `admin`; same as the server's `Role.is_admin`. */
export const isAdmin = (me: Me): boolean => me?.role === 'admin' || me?.role === 'owner'

export type RoleName = 'admin' | 'member' | 'viewer'

/** Role name shown on screen; `owner`, the old value of `admin`, shows as admin. */
export const roleOf = (role: components['schemas']['Role']): RoleName =>
  role === 'owner' ? 'admin' : role

/**
 * Whether the server listed the action in the response's `can`; the server's `access.can` decides.
 */
export const can = (subject: { can: Action[] }, action: Action): boolean =>
  subject.can.includes(action)

/** Why a visible action is disabled; the same sentences as the server's `access.REASONS`. */
export const DISABLED_REASON: Partial<Record<Action, string>> = {
  get run() {
    return i18n.t('common.access.run')
  },
  get edit() {
    return i18n.t('common.access.edit')
  },
  get delete_run() {
    return i18n.t('common.access.deleteRun')
  },
  get set_credential() {
    return i18n.t('common.access.setCredential')
  },
  get delete() {
    return i18n.t('common.access.delete')
  },
  get manage_access() {
    return i18n.t('common.access.manageAccess')
  },
  get transfer() {
    return i18n.t('common.access.transfer')
  },
}
