import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiError } from '@/api/client'
import { useModels } from '@/api/queries/catalog'
import { Input } from '@/components/ui/input'
import { priceOf } from '@/routes/runs/format'

/** Full name with the provider prefix, the value Harbor takes with -m. */
function fullName(provider: string, id: string): string {
  return `${provider}/${id}`
}

/**
 * Pick from the provider's models or type one; the list is the provider API proxied by the server.
 * Providers without an adapter return an empty list, leaving manual entry.
 */
export function ModelCombobox({
  id,
  provider,
  value,
  filter,
  onChange,
  placeholder,
}: {
  id: string
  provider: string
  value: string
  /** Text that filters the list; defaults to the input value.
   *
   * Keeps the list from collapsing to one row while the untouched default model is the value.
   */
  filter?: string
  onChange: (value: string) => void
  /** Placeholder for an empty field; defaults to the provider prefix */
  placeholder?: string
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const { data: models, isFetching, error } = useModels(provider)

  const query = (filter ?? value).trim().toLowerCase()
  const shown = (models ?? []).filter((model) =>
    fullName(provider, model.id).toLowerCase().includes(query),
  )

  return (
    <div className="relative">
      <Input
        id={id}
        role="combobox"
        aria-expanded={open}
        aria-controls={`${id}-list`}
        autoComplete="off"
        spellCheck={false}
        value={value}
        placeholder={
          placeholder ?? (provider ? `${provider}/…` : t('common.modelCombobox.pickProviderFirst'))
        }
        onChange={(event) => {
          onChange(event.target.value)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') setOpen(false)
        }}
        className="font-mono"
      />

      {open && (
        <div
          id={`${id}-list`}
          role="listbox"
          className="absolute z-20 mt-1 max-h-58 w-full overflow-y-auto rounded-lg border bg-popover p-1 shadow-lg"
        >
          {shown.map((model) => (
            <button
              key={model.id}
              type="button"
              role="option"
              aria-selected={value === fullName(provider, model.id)}
              // Handle before blur so the pick applies before the list closes.
              onMouseDown={(event) => {
                event.preventDefault()
                onChange(fullName(provider, model.id))
                setOpen(false)
              }}
              className="flex w-full items-baseline gap-2 rounded-md px-2 py-1.5 text-left hover:bg-muted"
            >
              <span className="truncate font-mono text-[12.5px]">
                {fullName(provider, model.id)}
              </span>
              <span className="ml-auto shrink-0 font-mono text-[11px] text-subtle">
                {priceOf(model)}
              </span>
            </button>
          ))}

          {shown.length === 0 && (
            <p className="px-2 py-3 text-center text-[11.5px] text-subtle">
              {isFetching
                ? t('common.modelCombobox.loading')
                : error
                  ? error instanceof ApiError && error.status === 422
                    ? t('common.modelCombobox.keyRejected')
                    : t('common.modelCombobox.loadFailed')
                  : models?.length
                    ? t('common.modelCombobox.empty')
                    : t('common.modelCombobox.noList', { provider })}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
