import { useState, type FormEvent } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { PasswordField } from '@/auth/password/PasswordField'
import { fieldErrors, useChangePassword, usePasswordState } from '@/auth/password/queries'
import { dottedDate } from '@/routes/workflows/format'

export function PasswordSettings() {
  const { t } = useTranslation()
  const { data: state } = usePasswordState()
  const [changing, setChanging] = useState(false)

  return (
    <section className="min-w-0 rounded-xl border bg-card">
      <div className="flex items-center justify-between gap-3 border-b px-5 py-3.5">
        <h2 className="text-[15px] font-semibold">{t('common.passwordSettings.title')}</h2>
        <Button size="sm" onClick={() => setChanging(true)}>
          {t('common.passwordSettings.change')}
        </Button>
      </div>
      <p className="px-5 py-3 text-[12.5px] text-muted-foreground">
        {t('common.passwordSettings.note')}
        {state && (
          <>
            {' '}
            <Trans
              i18nKey="common.passwordSettings.lastChanged"
              values={{ date: dottedDate(state.changed_at) }}
              components={{ date: <span className="font-mono" /> }}
            />
          </>
        )}
      </p>
      {changing && <ChangePasswordDialog onClose={() => setChanging(false)} />}
    </section>
  )
}

function ChangePasswordDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation()
  const change = useChangePassword()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const errors = fieldErrors(change.error)
  const general =
    change.error && Object.keys(errors).length === 0 ? change.error.message : undefined

  const submit = (event: FormEvent) => {
    event.preventDefault()
    change.mutate({ current_password: current, new_password: next }, { onSuccess: onClose })
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="p-5">
        <form className="grid gap-4" onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>{t('common.passwordSettings.change')}</DialogTitle>
            <DialogDescription>{t('common.passwordSettings.dialogDescription')}</DialogDescription>
          </DialogHeader>
          <PasswordField
            id="current-password"
            label={t('common.passwordSettings.current')}
            autoComplete="current-password"
            autoFocus
            value={current}
            onChange={setCurrent}
            error={errors.current_password}
          />
          <PasswordField
            id="new-password"
            label={t('common.passwordSettings.new')}
            autoComplete="new-password"
            value={next}
            onChange={setNext}
            error={errors.new_password}
            rule={t('common.signUpForm.passwordRule')}
          />
          {general && (
            <p role="alert" className="text-[12.5px] text-crit">
              {general}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={onClose}>
              {t('common.passwordSettings.cancel')}
            </Button>
            <Button type="submit" disabled={change.isPending || !current || !next}>
              {t('common.passwordSettings.change')}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
