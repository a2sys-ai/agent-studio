import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'

/**
 * Without a registered key submission fails with 422, so say so first and link to settings.
 * It can be closed so the form can still be viewed without a key.
 */
export function MissingKeyDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation()
  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <DialogContent className="flex flex-col gap-4 p-5">
        <DialogHeader>
          <DialogTitle>{t('experiments.missingKeyDialog.title')}</DialogTitle>
          <DialogDescription>{t('experiments.missingKeyDialog.description')}</DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="secondary">Close</Button>
          </DialogClose>
          <Button asChild>
            <Link to="/settings">Go to Settings</Link>
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
