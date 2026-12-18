import { Check, Trash2, TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiError, hasErrorText } from '@/api/client'
import { useDeleteUser, type User } from '@/api/queries/users'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogImpact,
  DialogImpactRow,
  DialogTitle,
} from '@/components/Dialog'
import { Button } from '@/components/ui/button'

/**
 * Row action of the Users table, hidden on the admin's own row. Only admins see the table, so
 * the last admin is always the viewer; the server refuses that case anyway.
 */
export function DeleteUser({ user, myEmail }: { user: User; myEmail: string | undefined }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  if (user.email === myEmail) return null
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        aria-label={t('users.delete.buttonLabel', { name: user.name })}
        onClick={() => setOpen(true)}
      >
        Delete
      </Button>
      {open && <DeleteUserDialog user={user} onClose={() => setOpen(false)} />}
    </>
  )
}

function DeleteUserDialog({ user, onClose }: { user: User; onClose: () => void }) {
  const { t } = useTranslation()
  const remove = useDeleteUser()
  const close = () => {
    if (!remove.isPending) onClose()
  }
  // The server's reason shows only when the language files have their own text for it.
  const reason =
    remove.error instanceof ApiError && hasErrorText(remove.error.code)
      ? remove.error.message
      : undefined
  return (
    <Dialog open onOpenChange={(next) => !next && close()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle className="inline-flex items-center gap-2">
            <TriangleAlert aria-hidden className="size-4 text-crit" />
            {t('users.delete.title')}
          </DialogTitle>
          <DialogDescription>
            <b className="font-semibold text-foreground">{user.name}</b> ({user.email}).{' '}
            {t('users.delete.cannotUndo')}
          </DialogDescription>
        </DialogHeader>
        <DialogImpact className="border">
          <DialogImpactRow
            className="justify-start [&>dd]:text-left"
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Trash2 aria-hidden className="size-3.5 text-crit" />
                <b className="font-semibold text-crit">{t('users.delete.goneLabel')}</b>
              </span>
            }
          >
            {t('users.delete.gone')}
          </DialogImpactRow>
          <DialogImpactRow
            className="justify-start [&>dd]:text-left"
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Check aria-hidden className="size-3.5 text-good" />
                <b className="font-semibold text-good">{t('users.delete.keptLabel')}</b>
              </span>
            }
          >
            {t('users.delete.kept')}
          </DialogImpactRow>
        </DialogImpact>
        <p className="text-xs text-muted-foreground">{t('users.delete.sameEmail')}</p>
        {remove.error && (
          <div role="alert" className="grid gap-0.5 text-xs">
            <p className="text-crit">{t('users.delete.failed')}</p>
            {reason && <p className="text-muted-foreground">{reason}</p>}
          </div>
        )}
        <DialogFooter>
          <Button variant="secondary" disabled={remove.isPending} onClick={close}>
            Cancel
          </Button>
          <Button
            variant="danger"
            disabled={remove.isPending}
            onClick={() => remove.mutate(user.email, { onSuccess: onClose })}
          >
            {remove.isPending ? t('users.delete.deleting') : 'Delete'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
