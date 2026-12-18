import { useTranslation } from 'react-i18next'

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { SHARE_BASES, type ShareBasis } from '@/routes/runs/modelUsage'

/** Select for the basis of per-model shares; the Models panel and problem list bars share it. */
export function ShareBasisSelect({
  value,
  onChange,
}: {
  value: ShareBasis
  onChange: (value: ShareBasis) => void
}) {
  const { t } = useTranslation()
  return (
    <label className="flex items-center gap-2 text-xs whitespace-nowrap text-muted-foreground">
      {t('runs.shareBasisSelect.label')}
      <Select value={value} onValueChange={(next) => onChange(next as ShareBasis)}>
        <SelectTrigger
          size="sm"
          aria-label={t('runs.shareBasisSelect.triggerLabel')}
          className="w-auto"
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {SHARE_BASES.map((basis) => (
            <SelectItem key={basis.value} value={basis.value}>
              {basis.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </label>
  )
}
