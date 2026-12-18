import { useTranslation } from 'react-i18next'

import { useAuthMethods, useMe } from '@/api/queries/auth'
import { enabledIn, settingsExtensions } from '@/auth/extensions'
import { PageHeader } from '@/components/PageHeader'
import { isAdmin } from '@/lib/access'
import { ApiKeysCard } from '@/routes/settings/ApiKeysCard'
import { ApiTokensCard } from '@/routes/settings/ApiTokensCard'

export function SettingsPage() {
  const { t } = useTranslation()
  const { data: me } = useMe()
  const { data: methods } = useAuthMethods()
  return (
    <>
      <PageHeader
        // Every signed-in person opens this screen; only admins are in the Admin area.
        eyebrow={isAdmin(me) ? 'Admin' : undefined}
        title="User Settings"
        description={t('settings.page.description')}
      />
      <div className="grid gap-3">
        <ApiKeysCard />
        <ApiTokensCard />
        {enabledIn(settingsExtensions, methods)
          .filter((extension) => extension.method === me?.signed_in_with)
          .map(({ method, Component }) => (
            <Component key={method} />
          ))}
      </div>
    </>
  )
}
