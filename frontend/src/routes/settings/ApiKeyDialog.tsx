import { useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiError } from '@/api/client'
import { KNOWN_ENDPOINTS, useUpsertApiKey, type ApiKey } from '@/api/queries/apiKeys'
import { Field } from '@/components/Field'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/Dialog'
import i18n from '@/i18n'
import { ACCOUNT_EMAIL_ERROR, ACCOUNT_EMAIL_PATTERN, ACCOUNT_EMAIL_TIP } from '@/lib/accountEmail'

/**
 * Same rule as PROVIDER_PATTERN in backend models/api_key.py;
 * the server returns 422 otherwise anyway.
 */
const PROVIDER_PATTERN = /^[a-z0-9][a-z0-9._-]*$/
// Same rule as the server's BASE_URL_PATTERN. Without this check, an address without a scheme
// would come back as a server 422 and be misreported as a rejected key.
const BASE_URL_PATTERN = /^https?:\/\//

// Provider that takes the issuing account email; Claude Code
// reports telemetry only for keys it calls at the official address.
const ACCOUNT_PROVIDER = 'anthropic'

const INPUT_CLASS =
  'h-9 w-full rounded-lg border border-input bg-muted px-2.5 text-[13px] focus:border-primary focus:outline-none'

export type ApiKeyDialogMode = 'add' | { replace: ApiKey }

type Props = {
  open: boolean
  mode: ApiKeyDialogMode
  keys: ApiKey[]
  /** Why the list is missing, or an empty string. Adding is blocked since an overwrite cannot be ruled out. */
  unchecked: string
  onClose: () => void
}

export function ApiKeyDialog({ open, mode, keys, unchecked, onClose }: Props) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="max-h-[90vh] w-[min(40rem,calc(100vw-1.75rem))] overflow-y-auto p-6">
        <DialogBody mode={mode} keys={keys} unchecked={unchecked} onClose={onClose} />
      </DialogContent>
    </Dialog>
  )
}

/**
 * Leave the field empty when the stored address is that
 * provider's official endpoint, which empty means.
 */
function storedBaseUrl(key: ApiKey): string {
  return key.base_url && key.base_url !== KNOWN_ENDPOINTS[key.provider] ? key.base_url : ''
}

function DialogBody({
  mode,
  keys,
  unchecked,
  onClose,
}: {
  mode: ApiKeyDialogMode
  keys: ApiKey[]
  unchecked: string
  onClose: () => void
}) {
  const { t } = useTranslation()
  const stored = mode === 'add' ? null : mode.replace
  const [provider, setProvider] = useState(stored?.provider ?? '')
  const [apiKey, setApiKey] = useState('')
  // null follows the address registered for the name; typed text is kept as is.
  const [typedBaseUrl, setTypedBaseUrl] = useState(stored ? storedBaseUrl(stored) : null)
  const [accountEmail, setAccountEmail] = useState(stored?.account_email ?? '')
  // The new key present when the email was entered; a
  // different key may come from another account, so ask again.
  const [emailKeyedTo, setEmailKeyedTo] = useState<string | null>(null)
  // Replacing goes to the current name's path with the new
  // name in the body; adding goes to the typed name's path.
  const upsert = useUpsertApiKey(stored?.provider ?? provider)
  const resetUpsert = upsert.reset
  useEffect(() => () => resetUpsert(), [resetUpsert])
  // The provider and verify flag of the last submit; the error follows these, not fields edited since.
  const [sent, setSent] = useState({ provider, verify: true })

  const overwrite = !stored ? keys.find((key) => key.provider === provider) : undefined
  const baseUrl = typedBaseUrl ?? (overwrite ? storedBaseUrl(overwrite) : '')
  const url = baseUrl.trim()
  const known = provider in KNOWN_ENDPOINTS
  const nameValid = PROVIDER_PATTERN.test(provider)
  const renamed = !!stored && provider !== stored.provider
  const taken = renamed && keys.some((key) => key.provider === provider)
  const urlValid = url === '' ? known : BASE_URL_PATTERN.test(url)
  const keyEntered = apiKey.trim() !== ''
  // An empty field means the official endpoint; the
  // server also compares the addresses it would call.
  const urlChanged =
    !!stored &&
    (url || KNOWN_ENDPOINTS[provider]) !== (stored.base_url ?? KNOWN_ENDPOINTS[stored.provider])
  // Replacing an anthropic key under another name also takes this field,
  // so a key saved without an email does not stay without one just by renaming.
  const hasAccount = provider === ACCOUNT_PROVIDER || stored?.provider === ACCOUNT_PROVIDER
  const emailStale = !!stored && keyEntered && emailKeyedTo !== apiKey
  const shownEmail = emailStale ? '' : accountEmail
  const email = shownEmail.trim()
  const emailInvalid = hasAccount && email !== '' && !ACCOUNT_EMAIL_PATTERN.test(email)
  const emailChanged = hasAccount && !!stored && email !== (stored.account_email ?? '')
  // anthropic requires the issuing account email; a key saved without one needs it filled to save.
  const emailMissing = hasAccount && email === ''
  // A changed key or address is checked with the provider
  // before saving; name or email changes save directly.
  const verify = !stored || keyEntered || urlChanged
  const blocked = !stored && provider !== '' && unchecked !== ''
  const ready =
    !blocked &&
    nameValid &&
    !taken &&
    urlValid &&
    !emailInvalid &&
    !emailMissing &&
    (stored ? renamed || keyEntered || urlChanged || emailChanged : keyEntered)
  const used = renamed && nameValid && !taken ? (stored?.in_use ?? []) : []

  const nameProblem = taken
    ? t('settings.apiKeyDialog.nameTaken')
    : provider !== '' && !nameValid
      ? t('settings.apiKeyDialog.namePattern')
      : undefined
  const nameHint =
    nameProblem ??
    (blocked ? unchecked : undefined) ??
    (overwrite ? t('settings.apiKeyDialog.overwrite') : undefined)

  const changeProvider = (value: string) => {
    setProvider(value.toLowerCase())
    // An empty Base URL follows the address registered
    // for the new name; a typed address is left alone.
    if (!stored && url === '') setTypedBaseUrl(null)
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || upsert.isPending) return
    setSent({ provider, verify })
    upsert.mutate(
      {
        api_key: keyEntered ? apiKey : null,
        base_url: url || null,
        ...(renamed ? { rename_to: provider } : {}),
        // Providers without this field do not send it, keeping the
        // stored value; for anthropic an empty one blocks saving.
        ...(hasAccount ? { account_email: email } : {}),
      },
      {
        onSuccess: () => {
          onClose()
        },
      },
    )
  }

  const busy = upsert.isPending
  const label = busy ? (verify ? 'Checking key…' : 'Saving…') : verify ? 'Verify and save' : 'Save'

  return (
    <>
      <DialogTitle>{stored ? `Replace ${stored.provider}` : 'Add provider'}</DialogTitle>
      <DialogDescription className="mt-1">
        {stored
          ? t('settings.apiKeyDialog.replaceDescription')
          : t('settings.apiKeyDialog.addDescription')}
      </DialogDescription>
      <form onSubmit={submit} noValidate className="mt-4">
        <Field
          label="Provider"
          htmlFor="key-provider"
          tip={t('settings.apiKeyDialog.providerTip')}
          hint={nameHint}
          hintTone={nameProblem ? 'error' : undefined}
        >
          <input
            id="key-provider"
            type="text"
            autoComplete="off"
            spellCheck={false}
            maxLength={50}
            value={provider}
            onChange={(event) => changeProvider(event.target.value)}
            placeholder={t('settings.apiKeyDialog.providerPlaceholder')}
            disabled={busy}
            autoFocus={!stored}
            className={`${INPUT_CLASS} font-mono`}
          />
        </Field>
        {stored && (
          <div className="-mt-3 mb-5 grid gap-1 text-[12.5px] text-muted-foreground">
            {used.length > 0 && (
              <p id="key-rename-note">
                {t('settings.apiKeyDialog.renameWorkflows', {
                  count: used.length,
                  names: used.join(', '),
                  provider,
                })}
              </p>
            )}
            <p>{t('settings.apiKeyDialog.renameNote')}</p>
          </div>
        )}
        <Field label={t('settings.apiKeyDialog.keyLabel')} htmlFor="key-value">
          <input
            id="key-value"
            type="password"
            autoComplete="off"
            maxLength={500}
            value={apiKey}
            onChange={(event) => {
              setApiKey(event.target.value)
              // Clearing the new key falls back to the current key's issuing email.
              if (stored && keyEntered && !event.target.value.trim()) {
                setAccountEmail(stored.account_email ?? '')
                setEmailKeyedTo(null)
              }
            }}
            placeholder={
              stored
                ? t('settings.apiKeyDialog.keyPlaceholder', { hint: stored.key_hint })
                : 'sk-...'
            }
            disabled={busy}
            autoFocus={!!stored}
            className={`${INPUT_CLASS} font-mono`}
          />
        </Field>
        <Field
          label={
            known
              ? t('settings.apiKeyDialog.baseUrlOptional')
              : t('settings.apiKeyDialog.baseUrlRequired')
          }
          htmlFor="key-base-url"
          tip={
            known
              ? t('settings.apiKeyDialog.baseUrlKnownTip', { provider })
              : t('settings.apiKeyDialog.baseUrlCustomTip')
          }
        >
          <input
            id="key-base-url"
            type="text"
            autoComplete="off"
            maxLength={500}
            value={baseUrl}
            onChange={(event) => setTypedBaseUrl(event.target.value)}
            placeholder={KNOWN_ENDPOINTS[provider] ?? 'https://...'}
            disabled={busy}
            className={INPUT_CLASS}
          />
        </Field>

        {hasAccount && (
          <Field
            label="Issuing account"
            htmlFor="key-account-email"
            tip={t('settings.apiKeyDialog.accountTip', { tip: ACCOUNT_EMAIL_TIP })}
            hint={emailInvalid ? ACCOUNT_EMAIL_ERROR : undefined}
            hintTone="error"
          >
            <input
              id="key-account-email"
              type="email"
              autoComplete="off"
              spellCheck={false}
              maxLength={320}
              value={shownEmail}
              onChange={(event) => {
                setAccountEmail(event.target.value)
                setEmailKeyedTo(apiKey)
              }}
              placeholder="name@example.com"
              disabled={busy}
              className={INPUT_CLASS}
            />
          </Field>
        )}

        {upsert.isError && (
          <p
            role="alert"
            className="mb-3.5 rounded-lg border border-crit/35 bg-crit-weak px-3 py-2 text-[12.5px] text-crit"
          >
            {errorMessage(upsert.error, sent.provider, sent.verify)}
          </p>
        )}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" size="sm" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" size="sm" disabled={busy || !ready}>
            {label}
          </Button>
        </div>
      </form>
    </>
  )
}

// Refusals of the Base URL itself, made before the key is checked; blaming the key would mislead.
const BASE_URL_REFUSALS: Record<string, string> = {
  private_base_url: 'settings.apiKeyDialog.privateBaseUrl',
  invalid_base_url: 'settings.apiKeyDialog.invalidBaseUrl',
}

function errorMessage(error: unknown, provider: string, verified: boolean): string {
  if (error instanceof ApiError && Object.hasOwn(BASE_URL_REFUSALS, error.code)) {
    return i18n.t(BASE_URL_REFUSALS[error.code])
  }
  if (error instanceof ApiError && verified) {
    // Separate failures the user can fix (rejected key) from ones to wait out (provider outage).
    if (error.status === 422) {
      return i18n.t('settings.apiKeyDialog.keyRejected', { provider })
    }
    if (error.status === 502) {
      return i18n.t('settings.apiKeyDialog.unreachable', { provider })
    }
  }
  if (error instanceof ApiError && error.status === 409) {
    return i18n.t('settings.apiKeyDialog.nameTaken')
  }
  return i18n.t('settings.apiKeyDialog.saveFailed')
}
