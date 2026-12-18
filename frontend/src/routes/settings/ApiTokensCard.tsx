import { Plus } from 'lucide-react'
import { useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiError } from '@/api/client'
import {
  MAX_TOKENS,
  useApiTokens,
  useCreateApiToken,
  useRevokeApiToken,
  type ApiToken,
  type ApiTokenCreated,
} from '@/api/queries/apiTokens'
import { Alert, AlertAction, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { asUtcDate } from '@/lib/date'
import { ListLoadError } from '@/routes/settings/ListLoadError'
import { dottedDate, monthDayTime } from '@/routes/workflows/format'

const EXPIRES = [
  ['30', '30 days'],
  ['90', '90 days'],
  ['365', '1 year'],
] as const
type Days = 30 | 90 | 365

/** Studio API Tokens section of User Settings. */
export function ApiTokensCard() {
  const { t } = useTranslation()
  const { data: tokens, isError, isFetching, refetch } = useApiTokens()
  const [creating, setCreating] = useState(false)
  const [fresh, setFresh] = useState<ApiTokenCreated | null>(null)
  const [copied, setCopied] = useState(false)
  // Expired tokens do not count toward the limit, as in the server's `create_token`.
  const live = (tokens ?? []).filter((token) => asUtcDate(token.expires_at) > new Date())
  // Rerender when the earliest token expires to update Expired and Create token.
  const nextExpiry = Math.min(...live.map((token) => asUtcDate(token.expires_at).getTime()))
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!Number.isFinite(nextExpiry)) return
    // setTimeout fires at once beyond 2^31-1 ms (about
    // 24.8 days), so cap the delay and measure again.
    const delay = Math.min(Math.max(nextExpiry - Date.now(), 0), 2 ** 31 - 1)
    const timer = setTimeout(() => setTick((count) => count + 1), delay)
    return () => clearTimeout(timer)
  }, [nextExpiry, tick])
  const full = live.length >= MAX_TOKENS

  const create = (
    // Without the list the limit cannot be counted, so creating is blocked.
    <Button size="sm" disabled={full || tokens === undefined} onClick={() => setCreating(true)}>
      <Plus aria-hidden />
      Create token
    </Button>
  )

  return (
    <section className="min-w-0 rounded-xl border bg-card">
      <div className="flex items-center justify-between gap-3 border-b px-5 py-3.5">
        <h2 className="text-[15px] font-semibold">Studio API Tokens</h2>
        {full ? (
          // The app has no global TooltipProvider, so this card provides one.
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <span tabIndex={0}>{create}</span>
              </TooltipTrigger>
              <TooltipContent>{t('settings.apiTokens.full', { count: MAX_TOKENS })}</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        ) : (
          create
        )}
      </div>
      <p className="px-5 pt-3 pb-1 text-[12.5px] text-muted-foreground">
        {t('settings.apiTokens.description')}
      </p>

      {fresh && (
        <div className="px-5 pt-2">
          <Alert tone="info">
            <AlertTitle>Token created · {fresh.name}</AlertTitle>
            <AlertDescription>
              <span className="font-mono break-all text-foreground">{fresh.token}</span>
              <br />
              {t('settings.apiTokens.created')}
            </AlertDescription>
            <AlertAction className="flex gap-2">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  void navigator.clipboard.writeText(fresh.token).then(
                    () => setCopied(true),
                    () => setCopied(false),
                  )
                }}
              >
                {copied ? 'Copied' : 'Copy'}
              </Button>
              <Button variant="secondary" size="sm" onClick={() => setFresh(null)}>
                Done
              </Button>
            </AlertAction>
          </Alert>
        </div>
      )}

      {isError && (
        <ListLoadError
          title={t('settings.apiTokens.loadFailed')}
          onRetry={() => void refetch()}
          retrying={isFetching}
        />
      )}
      {/* Keep loaded rows even if reloading fails, so they can still be revoked. */}
      {isError && !tokens?.length ? null : tokens === undefined ? (
        <p className="px-5 py-3 text-[12.5px] text-muted-foreground">
          {t('settings.apiTokens.loading')}
        </p>
      ) : tokens.length === 0 ? (
        <div className="flex flex-col items-center gap-2 px-5 py-14 text-center text-[13px] text-subtle">
          <strong className="font-medium text-muted-foreground">No API tokens yet</strong>
          <p className="max-w-md">{t('settings.apiTokens.emptyDescription')}</p>
        </div>
      ) : (
        // relative keeps the sr-only column headers from
        // widening the document outside the scroll area.
        <div className="relative overflow-x-auto">
          <table className="w-full text-left text-[12.5px]">
            <thead className="text-[11.5px] text-subtle">
              <tr className="border-b">
                <th className="px-5 py-2 font-semibold">Name</th>
                <th className="px-2 py-2 font-semibold">Token</th>
                <th className="px-2 py-2 font-semibold">Created</th>
                <th className="px-2 py-2 font-semibold">Last used</th>
                <th className="px-2 py-2 font-semibold">Expires</th>
                <th className="px-5 py-2">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {(tokens ?? []).map((token) => (
                <TokenRow
                  key={token.id}
                  token={token}
                  expired={!live.includes(token)}
                  onRevoked={() => fresh?.id === token.id && setFresh(null)}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {creating && (
        <CreateTokenDialog
          onClose={() => setCreating(false)}
          onCreated={(made) => {
            setCopied(false)
            setFresh(made)
            setCreating(false)
          }}
        />
      )}
    </section>
  )
}

function TokenRow({
  token,
  expired,
  onRevoked,
}: {
  token: ApiToken
  expired: boolean
  onRevoked: () => void
}) {
  const { t } = useTranslation()
  const revoke = useRevokeApiToken()
  // Ask once more in place so one stray click does not delete it.
  const [confirming, setConfirming] = useState(false)
  return (
    <tr className="border-b last:border-b-0">
      <td className="px-5 py-3 font-mono text-[13px] font-semibold">{token.name}</td>
      <td className="px-2 py-3 font-mono whitespace-nowrap">ast_••••{token.hint}</td>
      <td className="px-2 py-3 font-mono whitespace-nowrap text-muted-foreground">
        {dottedDate(token.created_at)}
      </td>
      <td className="px-2 py-3 font-mono whitespace-nowrap text-muted-foreground">
        {monthDayTime(token.last_used_at)}
      </td>
      <td className="px-2 py-3 font-mono whitespace-nowrap text-muted-foreground">
        {dottedDate(token.expires_at)}
        {expired && <span className="ml-1.5 font-sans text-crit">Expired</span>}
      </td>
      <td className="px-5 py-3">
        <div className="flex flex-wrap items-center justify-end gap-2">
          {revoke.isError && (
            <span role="alert" className="text-[12px] text-crit">
              {t('settings.apiTokens.revokeFailed')}
            </span>
          )}
          {confirming || revoke.isError ? (
            <Button
              variant="destructive"
              size="sm"
              disabled={revoke.isPending}
              onClick={() => revoke.mutate(token.id, { onSuccess: onRevoked })}
              onBlur={() => setConfirming(false)}
            >
              Confirm revoke
            </Button>
          ) : (
            <Button
              variant="outline"
              size="sm"
              aria-label={`Revoke ${token.name}`}
              onClick={() => setConfirming(true)}
            >
              Revoke
            </Button>
          )}
        </div>
      </td>
    </tr>
  )
}

function CreateTokenDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: (made: ApiTokenCreated) => void
}) {
  const { t } = useTranslation()
  const create = useCreateApiToken()
  const [name, setName] = useState('')
  const [days, setDays] = useState('90')
  const [invalid, setInvalid] = useState<string | null>(null)
  // Editing Name hides the shown server error; reset would
  // also cancel the success callback of a pending request.
  const [dismissed, setDismissed] = useState<Error | null>(null)
  const serverError = create.error === dismissed ? null : create.error
  // A duplicate-name rejection shows only while the field still holds the name that was sent.
  const staleConflict =
    serverError instanceof ApiError &&
    serverError.code === 'token_name_taken' &&
    create.variables?.name !== name.trim()
  const error = invalid ?? (staleConflict ? undefined : serverError?.message)

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const trimmed = name.trim()
    let problem: string | null = null
    if (!trimmed) problem = t('settings.apiTokens.nameRequired')
    else if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(trimmed))
      problem = t('settings.apiTokens.nameInvalid')
    setInvalid(problem)
    if (problem) return
    create.mutate(
      { name: trimmed, expires_in_days: Number(days) as Days },
      { onSuccess: onCreated },
    )
  }

  return (
    <Dialog open onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="p-5">
        <form className="grid gap-4" onSubmit={submit} noValidate>
          <DialogHeader>
            <DialogTitle>Create API token</DialogTitle>
            <DialogDescription>{t('settings.apiTokens.dialogDescription')}</DialogDescription>
          </DialogHeader>
          <Field>
            <FieldLabel htmlFor="token-name">Name</FieldLabel>
            <Input
              id="token-name"
              className="font-mono"
              autoComplete="off"
              autoFocus
              maxLength={40}
              placeholder="laptop-cli"
              aria-invalid={!!error || undefined}
              value={name}
              onChange={(event) => {
                setName(event.target.value)
                setInvalid(null)
                setDismissed(create.error)
              }}
            />
            <FieldDescription>{t('settings.apiTokens.nameHint')}</FieldDescription>
          </Field>
          <Field>
            <FieldLabel id="token-expires">Expires</FieldLabel>
            <Select value={days} onValueChange={setDays}>
              <SelectTrigger aria-labelledby="token-expires">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {EXPIRES.map(([value, label]) => (
                  <SelectItem key={value} value={value}>
                    {label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          {error && (
            <Alert tone="crit">
              <AlertDescription className="text-foreground">{error}</AlertDescription>
            </Alert>
          )}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={create.isPending}>
              Create
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
