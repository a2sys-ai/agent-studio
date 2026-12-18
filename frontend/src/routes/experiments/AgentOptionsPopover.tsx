/* eslint-disable react-refresh/only-export-components */
import { Settings, X } from 'lucide-react'
import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import type { Runtime } from '@/api/queries/agents'
import { InfoTip } from '@/components/InfoTip'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { toast } from '@/components/ui/toast'
import i18n from '@/i18n'
import { cn } from '@/lib/utils'

/** MAX_AGENT_OPTION_LENGTH in models/run.py: limit of one text field. */
const MAX_OPTION_LENGTH = 1000
/**
 * MAX_AGENT_OPTIONS_ENV_LENGTH in services/runs.py: limit of all SDK agent options combined.
 * The server measures compact `json.dumps(..., ensure_ascii=False)`, as `JSON.stringify` writes it.
 */
export const MAX_OPTIONS_ENV_LENGTH = 2000
/** Unchosen value of a choice field; never collides with an option's choices. */
const DEFAULT_CHOICE = '(default)'

type Value = string | number
/**
 * `agent_options` of a submission: flat for runtime
 * options, nested like `AGENT_OPTIONS` for SDK agents.
 */
export type AgentOptions = Record<string, Value | Record<string, Value | Record<string, Value>>>

/** One field behind the gear. */
export type OptionField = {
  /**
   * Field key: the option name, or `run.<name>` and `extensions.<id>.<name>` for SDK agents.
   * Only for field state and Toast text; never split, since extension ids may contain dots.
   */
  key: string
  name: string
  /** SDK agent group: `run` or an extension id; null for runtime options. */
  group: { kind: 'run' } | { kind: 'extension'; id: string } | null
  type: 'integer' | 'number' | 'string'
  choices: string[]
  /** Option declared `str` by Harbor but meaningful only as a number; its shape is checked. */
  numeric: boolean
  viaLitellm: boolean
  placeholder: string
  tip: string
}

/**
 * Shape of numeric text options; must match the server's
 * `runs._NUMERIC` so values passed here are accepted.
 */
const NUMERIC = /^-?\d+(\.\d+)?$/

/** Compare version numbers field by field as numbers, ignoring a leading `v`. */
function compareVersions(a: string, b: string) {
  const parts = (v: string) =>
    v
      .replace(/^v/, '')
      .split('.')
      .map((part) => parseInt(part, 10) || 0)
  const x = parts(a)
  const y = parts(b)
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (x[i] ?? 0) - (y[i] ?? 0)
    if (d) return d
  }
  return 0
}

function within(version: string | null, since: string | null, until: string | null) {
  if (!version) return true
  return (
    (!since || compareVersions(version, since) >= 0) &&
    (!until || compareVersions(version, until) <= 0)
  )
}

function rangeOf(since: string | null, until: string | null) {
  if (since && until) return `${since} ~ ${until}`
  if (since) return i18n.t('experiments.agentOptionsPopover.rangeSince', { version: since })
  if (until) return i18n.t('experiments.agentOptionsPopover.rangeUntil', { version: until })
  return ''
}

const secretNote = () => i18n.t('experiments.agentOptionsPopover.secretNote')

/** Placeholder for a catalog default: `Default` for empty text, else the value in parentheses. */
function placeholderOf(value: unknown) {
  if (value === undefined || value === '') return 'Default'
  return `Default (${value === null ? i18n.t('experiments.agentOptionsPopover.none') : String(value)})`
}

/**
 * Option fields the picked version accepts; SDK agents get none.
 * Versioned runtimes filter up to `options_checked_version`; newer picks go to `unchecked`.
 */
export function optionsFor(
  runtime: Runtime | undefined,
  version: string | null,
): { fields: OptionField[]; unchecked: string | null } {
  if (!runtime) return { fields: [], unchecked: null }
  if (runtime.takes_log_level) return { fields: [], unchecked: null }
  const checked = runtime.options_checked_version
  const picked = runtime.takes_version ? version : null
  const newer = picked && checked && compareVersions(picked, checked) > 0 ? picked : null
  const basis = newer ? checked : picked
  const fields = runtime.options
    .filter((option) => within(basis, option.since, option.until))
    .map((option) => {
      const range = rangeOf(option.since, option.until)
      const valueSince = Object.entries(option.value_since)
      const free = option.type === 'string' && !option.choices.length && !option.numeric
      return {
        key: option.name,
        name: option.name,
        group: null,
        type: option.type,
        choices: option.choices.filter((choice) =>
          within(basis, option.value_since[choice] ?? null, null),
        ),
        numeric: option.numeric,
        viaLitellm: option.via_litellm,
        // Only defaults set by the Harbor adapter are shown;
        // null means the CLI decides by version and model.
        placeholder: option.default === null ? 'Default' : placeholderOf(option.default),
        tip: [
          range ? i18n.t('experiments.agentOptionsPopover.acceptedVersions', { range }) : '',
          valueSince.length
            ? i18n.t('experiments.agentOptionsPopover.valueVersions', {
                list: valueSince
                  .map(([value, since]) =>
                    i18n.t('experiments.agentOptionsPopover.valueSince', { value, since }),
                  )
                  .join(', '),
              })
            : '',
          free ? secretNote() : '',
          option.via_litellm ? i18n.t('experiments.agentOptionsPopover.viaLitellm') : '',
        ]
          .filter(Boolean)
          .join(' · '),
      }
    })
  return { fields, unchecked: newer }
}

/**
 * Field text as submission values, leaving out empty fields and values not in the current fields.
 * Bad numeric values land in `errors`; for SDK agent fields `payload` is nested.
 */
export function optionValuesOf(fields: OptionField[], texts: Record<string, string>) {
  const values: Record<string, Value> = {}
  const errors: Record<string, string> = {}
  for (const field of fields) {
    const text = texts[field.key] ?? ''
    if (text.trim() === '') continue
    if (field.choices.length > 0) {
      // Choices are drawn as text; SDK agent numeric options
      // go back to numbers since the server expects them.
      if (field.choices.includes(text))
        values[field.key] = field.type === 'string' ? text : Number(text)
      continue
    }
    if (field.type === 'string') {
      if (field.numeric && !NUMERIC.test(text))
        errors[field.key] = i18n.t('experiments.agentOptionsPopover.enterNumber')
      else values[field.key] = text
      continue
    }
    const n = Number(text)
    if (!Number.isFinite(n) || (field.type === 'integer' && !Number.isInteger(n)))
      errors[field.key] = i18n.t(
        field.type === 'integer'
          ? 'experiments.agentOptionsPopover.enterInteger'
          : 'experiments.agentOptionsPopover.enterNumber',
      )
    else values[field.key] = n
  }
  let payload: AgentOptions | null = null
  for (const field of fields) {
    if (!(field.key in values)) continue
    payload ??= {}
    const value = values[field.key]
    if (!field.group) payload[field.name] = value
    else if (field.group.kind === 'run')
      payload.run = { ...(payload.run as Record<string, Value>), [field.name]: value }
    else {
      const extensions = (payload.extensions ?? {}) as Record<string, Record<string, Value>>
      payload.extensions = {
        ...extensions,
        [field.group.id]: { ...extensions[field.group.id], [field.name]: value },
      }
    }
  }
  return { values, errors, payload }
}

/**
 * Keys of entered values the current version (commit for SDK agents) does not accept.
 * After a version change or a Duplicate prefill, these are removed and reported in a Toast.
 */
export function droppedByVersion(fields: OptionField[], texts: Record<string, string>) {
  const byKey = new Map(fields.map((field) => [field.key, field]))
  return Object.entries(texts)
    .filter(([key, text]) => {
      if (text.trim() === '') return false
      const field = byKey.get(key)
      return !field || (field.choices.length > 0 && !field.choices.includes(text))
    })
    .map(([key]) => key)
}

/**
 * Duration of the Toast about values removed by a
 * version change; longer than the default 4 seconds.
 */
const DROP_TOAST_MS = 5000

/**
 * Gear at the right end of an Agent row and the option fields it opens.
 * Once fields are `ready` and on each `basis` change, rejected values go to `onDrop` with a Toast.
 */
export function AgentOptionsPopover({
  agentName,
  runtimeName,
  version,
  fields,
  unchecked,
  checkedVersion,
  empty,
  texts,
  errors,
  litellm,
  count,
  bad,
  summary,
  basis,
  ready,
  onChange,
  onDrop,
  children,
}: {
  agentName: string
  runtimeName: string
  version: string
  fields: OptionField[]
  unchecked: string | null
  checkedVersion: string | null
  /** Text shown when there are no fields, also while loading or after a load failure. */
  empty: { text: string; crit?: boolean }
  texts: Record<string, string>
  errors: Record<string, string>
  /** Field key → models to which LiteLLM may not send that value. */
  litellm: Record<string, string[]>
  count: number
  bad: boolean
  summary: string
  basis: string
  /** Whether the fields are settled. */
  ready: boolean
  onChange: (key: string, text: string) => void
  onDrop: (keys: string[]) => void
  children?: ReactNode
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const label = `${agentName} options`
  // Check once per basis, so StrictMode running the effect twice still shows one Toast.
  const checked = useRef<string | null>(null)
  useEffect(() => {
    if (!ready || checked.current === basis) return
    checked.current = basis
    const dropped = droppedByVersion(fields, texts)
    if (dropped.length === 0) return
    toast(
      t('experiments.agentOptionsPopover.droppedToast', {
        agent: agentName,
        version: version || '?',
        values: dropped.map((key) => `${key}=${texts[key]}`).join(', '),
      }),
      { duration: DROP_TOAST_MS },
    )
    onDrop(dropped)
  }, [ready, basis, fields, texts, agentName, version, onDrop, t])
  const groupOf = (field: OptionField) =>
    !field.group ? '' : field.group.kind === 'run' ? 'run' : `extensions.${field.group.id}`
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant={open ? 'secondary' : 'ghost'}
          size="xs"
          aria-label={label}
          title={`${label}: ${summary}`}
          className={cn(
            // While open, the variant's aria-expanded background would cover the red one;
            // keep that state red too so the white gear stays visible.
            bad
              ? 'bg-crit text-white hover:bg-crit aria-expanded:bg-crit'
              : count
                ? 'text-primary'
                : 'text-muted-foreground',
          )}
        >
          <Settings className="size-3.5" />
          {count > 0 && !bad && <span className="tabular-nums">{count}</span>}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        aria-label={label}
        className="max-h-[60vh] w-[min(440px,calc(100vw-2rem))] gap-0 overflow-auto rounded-md border p-0 ring-0"
      >
        <div className="sticky top-0 z-10 flex items-center gap-2 border-b bg-popover px-3 pt-3 pb-2">
          <b className="text-[13px]">{label}</b>
          <span className="min-w-0 truncate font-mono text-xs text-muted-foreground">
            {runtimeName} @ {version || '?'}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            className="ml-auto"
            aria-label="Close options"
            onClick={() => setOpen(false)}
          >
            <X />
          </Button>
        </div>
        <div className="grid gap-3 p-3">
          {unchecked && checkedVersion && (
            <p className="text-xs text-warn">
              {t('experiments.agentOptionsPopover.unchecked', {
                unchecked,
                checked: checkedVersion,
              })}
            </p>
          )}
          {fields.length === 0 ? (
            <p className={cn('text-xs', empty.crit ? 'text-crit' : 'text-muted-foreground')}>
              {empty.text}
            </p>
          ) : (
            <div className="grid grid-cols-[minmax(0,9rem)_minmax(0,1fr)] items-start gap-x-3 gap-y-3">
              {fields.map((field, index) => {
                const group = groupOf(field)
                const head = group !== '' && (index === 0 || group !== groupOf(fields[index - 1]))
                const text = texts[field.key] ?? ''
                const error = errors[field.key]
                const drops = !error ? litellm[field.key] : undefined
                const fieldLabel = `${agentName} ${field.key}`
                return (
                  <Fragment key={field.key}>
                    {head && (
                      <span className="col-span-full pt-1 font-mono text-[11px] font-semibold text-muted-foreground">
                        {group}
                      </span>
                    )}
                    <span className="inline-flex min-h-8 min-w-0 items-center gap-1 font-mono text-xs">
                      <span className="truncate" title={field.name}>
                        {field.name}
                      </span>
                      {field.tip && <InfoTip text={field.tip} />}
                    </span>
                    <span className="grid min-w-0 gap-0.5">
                      {field.choices.length > 0 ? (
                        <Select
                          value={field.choices.includes(text) ? text : DEFAULT_CHOICE}
                          onValueChange={(value) =>
                            value && onChange(field.key, value === DEFAULT_CHOICE ? '' : value)
                          }
                        >
                          <SelectTrigger size="sm" aria-label={fieldLabel} className="w-full">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value={DEFAULT_CHOICE}>{field.placeholder}</SelectItem>
                            {field.choices.map((choice) => (
                              <SelectItem key={choice} value={choice}>
                                {choice}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      ) : (
                        <Input
                          aria-label={fieldLabel}
                          aria-invalid={error ? true : undefined}
                          type={field.type === 'string' ? 'text' : 'number'}
                          step={field.type === 'integer' ? 1 : 'any'}
                          maxLength={field.type === 'string' ? MAX_OPTION_LENGTH : undefined}
                          placeholder={field.placeholder}
                          value={text}
                          onChange={(event) => onChange(field.key, event.target.value)}
                        />
                      )}
                      {error && <span className="text-xs text-crit">{error}</span>}
                      {drops && (
                        <span className="text-xs text-warn">
                          {t('experiments.agentOptionsPopover.litellmDrops', {
                            models: drops.join(', '),
                          })}
                        </span>
                      )}
                    </span>
                  </Fragment>
                )
              })}
            </div>
          )}
          {children}
        </div>
      </PopoverContent>
    </Popover>
  )
}
