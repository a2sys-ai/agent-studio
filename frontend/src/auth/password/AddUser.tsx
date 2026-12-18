import { Plus } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { PasswordField } from '@/auth/password/PasswordField'
import { fieldErrors, useCreateUser } from '@/auth/password/queries'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

const ROLES = ['admin', 'member', 'viewer'] as const
type Role = (typeof ROLES)[number]

export function AddUser() {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>
        <Plus aria-hidden />
        {t('common.addUser.title')}
      </Button>
      {open && <AddUserDialog onClose={() => setOpen(false)} />}
    </>
  )
}

function AddUserDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation()
  const create = useCreateUser()
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('member')
  const [password, setPassword] = useState('')
  const errors = fieldErrors(create.error)
  const general =
    create.error && Object.keys(errors).length === 0 ? create.error.message : undefined

  const submit = (event: FormEvent) => {
    event.preventDefault()
    create.mutate({ name, email, role, password }, { onSuccess: onClose })
  }

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="p-5">
        <form className="grid gap-4" onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>{t('common.addUser.title')}</DialogTitle>
            <DialogDescription>{t('common.addUser.description')}</DialogDescription>
          </DialogHeader>
          <Field>
            <FieldLabel htmlFor="add-user-name">{t('common.addUser.name')}</FieldLabel>
            <Input
              id="add-user-name"
              autoComplete="off"
              autoFocus
              aria-invalid={!!errors.name || undefined}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
            {errors.name && (
              <p role="alert" className="text-[12.5px] text-crit">
                {errors.name}
              </p>
            )}
          </Field>
          <Field>
            <FieldLabel htmlFor="add-user-email">{t('common.addUser.email')}</FieldLabel>
            <Input
              id="add-user-email"
              type="email"
              autoComplete="off"
              aria-invalid={!!errors.email || undefined}
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
            {errors.email && (
              <p role="alert" className="text-[12.5px] text-crit">
                {errors.email}
              </p>
            )}
          </Field>
          <Field>
            <FieldLabel id="add-user-role">{t('common.addUser.role')}</FieldLabel>
            <Select value={role} onValueChange={(next) => setRole(next as Role)}>
              <SelectTrigger aria-labelledby="add-user-role">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {ROLES.map((name) => (
                  <SelectItem key={name} value={name}>
                    {name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <PasswordField
            id="add-user-password"
            label={t('common.addUser.password')}
            autoComplete="new-password"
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
              {t('common.addUser.cancel')}
            </Button>
            <Button type="submit" disabled={create.isPending || !name || !email || !password}>
              {t('common.addUser.title')}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
