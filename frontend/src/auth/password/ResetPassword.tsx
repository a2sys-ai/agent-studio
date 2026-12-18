import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { PasswordField } from '@/auth/password/PasswordField'
import { fieldErrors, useResetPassword } from '@/auth/password/queries'
import type { User } from '@/api/queries/users'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'

export function ResetPassword({ user, myEmail }: { user: User; myEmail: string | undefined }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  if (user.sign_in_method !== 'password' || user.email === myEmail) return null
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        aria-label={t('common.resetPassword.buttonLabel', { name: user.name })}
        onClick={() => setOpen(true)}
      >
        {t('common.resetPassword.title')}
      </Button>
      {open && <ResetPasswordDialog user={user} onClose={() => setOpen(false)} />}
    </>
  )
}

function ResetPasswordDialog({ user, onClose }: { user: User; onClose: () => void }) {
  const { t } = useTranslation()
  const reset = useResetPassword()
  const [password, setPassword] = useState('')
  const errors = fieldErrors(reset.error)
  const general = reset.error && Object.keys(errors).length === 0 ? reset.error.message : undefined

  const submit = (event: FormEvent) => {
    event.preventDefault()
    reset.mutate({ email: user.email, password }, { onSuccess: onClose })
  }

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="p-5">
        <form className="grid gap-4" onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>{t('common.resetPassword.title')}</DialogTitle>
            <DialogDescription>{t('common.resetPassword.description')}</DialogDescription>
          </DialogHeader>
          <PasswordField
            id="reset-password"
            label={t('common.resetPassword.password')}
            autoComplete="new-password"
            autoFocus
            value={password}
            onChange={setPassword}
            error={errors.password}
            rule={t('common.signUpForm.passwordRule')}
          />
          {general && (
            <p role="alert" className="text-[12.5px] text-crit">
              {general}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={onClose}>
              {t('common.resetPassword.cancel')}
            </Button>
            <Button type="submit" disabled={reset.isPending || !password}>
              {t('common.resetPassword.title')}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
