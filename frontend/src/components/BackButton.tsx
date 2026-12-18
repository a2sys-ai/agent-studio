import { ChevronLeft } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import { Button } from '@/components/ui/button'
import type { Crumb } from '@/layouts/crumbs'

/**
 * Back button left of the title; with several crumbs
 * it goes to the last one, the screen right above.
 */
export function BackButton({ back }: { back?: Crumb | Crumb[] }) {
  const { t } = useTranslation()
  const target = [back].flat().at(-1)
  if (!target) return null
  const label = t('common.backButton.label', { label: target.label })
  return (
    <Button asChild variant="ghost" size="icon-sm" className="-ml-1.5 shrink-0" title={label}>
      <Link to={target.to} aria-label={label}>
        <ChevronLeft aria-hidden />
      </Link>
    </Button>
  )
}
