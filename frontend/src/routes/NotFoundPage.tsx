import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import { EmptyState } from '@/components/EmptyState'
import { Button } from '@/components/ui/button'

const MENUS = {
  experiments: { label: 'Experiments', to: '/experiments' },
} as const

export function NotFoundPage({ menu = 'experiments' }: { menu?: keyof typeof MENUS }) {
  const { t } = useTranslation()
  const { label, to } = MENUS[menu]
  return (
    <EmptyState
      title="Page Not Found"
      description={t('common.notFound.description')}
      action={
        <Button variant="outline" size="sm" asChild>
          <Link to={to}>Go to {label}</Link>
        </Button>
      }
    />
  )
}
