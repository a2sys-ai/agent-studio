import type { TFunction } from 'i18next'
import { Plus } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { KNOWN_ENDPOINTS, useApiKeys, useDeleteApiKey, type ApiKey } from '@/api/queries/apiKeys'
import { Button } from '@/components/ui/button'
import { ApiKeyDialog, type ApiKeyDialogMode } from '@/routes/settings/ApiKeyDialog'
import { ListLoadError } from '@/routes/settings/ListLoadError'
import { dottedDate } from '@/routes/workflows/format'

// Keep the last mode after closing so the title does not change during the close animation.
type DialogState = { mode: ApiKeyDialogMode; open: boolean }

export function ApiKeysCard() {
  const { t } = useTranslation()
  const { data: keys, isError, isFetching, refetch } = useApiKeys()
  const [dialog, setDialog] = useState<DialogState>({ mode: 'add', open: false })

  return (
    <section className="min-w-0 rounded-xl border bg-card">
      <div className="flex items-center justify-between gap-3 border-b px-5 py-3.5">
        <h2 className="text-[15px] font-semibold">API Keys</h2>
        <Button size="sm" onClick={() => setDialog({ mode: 'add', open: true })}>
          <Plus aria-hidden />
          Add provider
        </Button>
      </div>
      <p className="px-5 pt-3 pb-1 text-[12.5px] text-muted-foreground">
        {t('settings.apiKeys.description')}
      </p>

      {isError && (
        <ListLoadError
          title={t('settings.apiKeys.loadFailed')}
          onRetry={() => void refetch()}
          retrying={isFetching}
        />
      )}
      {/* Keep loaded rows even if reloading fails, so they can still be replaced or revoked. */}
      {isError && !keys?.length ? null : keys === undefined ? (
        <p className="px-5 py-3 text-[12.5px] text-muted-foreground">
          {t('settings.apiKeys.loading')}
        </p>
      ) : keys.length === 0 ? (
        <div className="flex flex-col items-center gap-2 px-5 py-14 text-center text-[13px] text-subtle">
          <strong className="font-medium text-muted-foreground">No API keys yet</strong>
          <p className="max-w-md">{t('settings.apiKeys.emptyDescription')}</p>
        </div>
      ) : (
        // relative keeps the sr-only column headers from
        // widening the document outside the scroll area.
        <div className="relative overflow-x-auto">
          <table className="w-full text-left text-[12.5px]">
            <thead className="text-[11.5px] text-subtle">
              <tr className="border-b">
                <th className="px-5 py-2 font-semibold">Provider</th>
                <th className="px-2 py-2 font-semibold">Key</th>
                <th className="px-2 py-2 font-semibold">Base URL</th>
                <th className="px-2 py-2 font-semibold">Saved</th>
                <th className="px-5 py-2">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {(keys ?? []).map((key) => (
                <KeyRow
                  key={key.provider}
                  stored={key}
                  onReplace={() => setDialog({ mode: { replace: key }, open: true })}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}

      <ApiKeyDialog
        open={dialog.open}
        mode={dialog.mode}
        keys={keys ?? []}
        unchecked={
          keys !== undefined
            ? ''
            : isError
              ? t('settings.apiKeys.uncheckedFailed')
              : t('settings.apiKeys.uncheckedLoading')
        }
        onClose={() => setDialog((current) => ({ ...current, open: false }))}
      />
    </section>
  )
}

/** Stored address; empty or official addresses show the official one with (default). */
function baseUrlOf(key: ApiKey, t: TFunction): string {
  const official = KNOWN_ENDPOINTS[key.provider]
  return !key.base_url || key.base_url === official
    ? t('settings.apiKeys.defaultBaseUrl', { url: official })
    : key.base_url
}

function KeyRow({ stored, onReplace }: { stored: ApiKey; onReplace: () => void }) {
  const { t } = useTranslation()
  return (
    <tr className="border-b last:border-b-0">
      <td className="px-5 py-3 font-mono text-[13px] font-semibold">{stored.provider}</td>
      <td className="px-2 py-3 font-mono whitespace-nowrap">••••{stored.key_hint}</td>
      <td className="px-2 py-3 font-mono [overflow-wrap:anywhere] text-muted-foreground">
        {baseUrlOf(stored, t)}
      </td>
      <td className="px-2 py-3 font-mono whitespace-nowrap text-muted-foreground">
        {dottedDate(stored.updated_at)}
      </td>
      <td className="px-5 py-3">
        <div className="flex flex-wrap items-center justify-end gap-1.5">
          <Button variant="outline" size="sm" onClick={onReplace}>
            Replace
          </Button>
          <DeleteButton provider={stored.provider} />
        </div>
      </td>
    </tr>
  )
}

function DeleteButton({ provider }: { provider: string }) {
  const { t } = useTranslation()
  const remove = useDeleteApiKey(provider)
  // Ask once more in place so one stray click does not delete it.
  const [confirming, setConfirming] = useState(false)

  if (!confirming && !remove.isError) {
    return (
      <Button variant="outline" size="sm" onClick={() => setConfirming(true)}>
        Delete
      </Button>
    )
  }
  return (
    <span className="flex items-center gap-2">
      {remove.isError && (
        <span role="alert" className="text-[12px] text-crit">
          {t('settings.apiKeys.deleteFailed')}
        </span>
      )}
      <Button
        variant="destructive"
        size="sm"
        onClick={() => remove.mutate()}
        disabled={remove.isPending}
        onBlur={() => setConfirming(false)}
      >
        Confirm delete
      </Button>
    </span>
  )
}
