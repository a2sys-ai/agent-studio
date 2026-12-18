import { useTranslation } from 'react-i18next'

import { DialogFooter } from '@/components/Dialog'
import { Button } from '@/components/ui/button'

export function DiscardFooter({
  onKeep,
  onDiscard,
}: {
  onKeep: () => void
  onDiscard: () => void
}) {
  const { t } = useTranslation()
  return (
    <DialogFooter>
      <p role="alert" className="mr-auto self-center text-[13px] text-warn">
        {t('experiments.discardFooter.unsavedWarning')}
      </p>
      <Button type="button" variant="secondary" onClick={onKeep}>
        Keep editing
      </Button>
      <Button type="button" variant="danger" onClick={onDiscard}>
        Discard
      </Button>
    </DialogFooter>
  )
}
