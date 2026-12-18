import { Command as CommandPrimitive } from 'cmdk'
import { ChevronDownIcon } from 'lucide-react'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { SEARCH_MIN, useUserSearch, type UserMatch } from '@/api/queries/users'
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover'

function Highlight({ text, query }: { text: string; query: string }) {
  const at = query ? text.toLowerCase().indexOf(query) : -1
  if (at < 0) return text
  return (
    <>
      {text.slice(0, at)}
      <mark className="rounded-[2px] bg-primary-weak px-px text-foreground">
        {text.slice(at, at + query.length)}
      </mark>
      {text.slice(at + query.length)}
    </>
  )
}

/**
 * Pick a user found by name or email; like `components/ui/combobox.tsx` but searched on the server.
 * Picking clears the field, or keeps the picked email with `keepPicked`.
 */
export function UserSearch({
  label,
  keepPicked,
  disabled,
  invalid,
  describedBy,
  blocked,
  onPick,
  onInput,
}: {
  /**
   * Accessible name of the search field; cmdk sets its
   * own id and label, so `htmlFor` cannot link them.
   */
  label: string
  keepPicked?: boolean
  disabled?: boolean
  invalid?: boolean
  describedBy?: string
  /** Why a user cannot be picked, or null when they can. */
  blocked: (user: UserMatch) => string | null
  onPick: (user: UserMatch) => void
  onInput?: () => void
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const anchor = useRef<HTMLDivElement>(null)
  const q = query.trim().toLowerCase()
  const { data, isError } = useUserSearch(q)
  const found = q.length >= SEARCH_MIN ? data : undefined
  const rows = found?.items ?? []
  const close = () => setOpen(false)

  let note: string | null = null
  if (q.length < SEARCH_MIN) note = t('common.userSearch.tooShort')
  else if (isError) note = t('common.userSearch.failed')
  else if (found && rows.length === 0)
    note = t('common.userSearch.noMatch', { query: query.trim() })

  return (
    <CommandPrimitive label={label} shouldFilter={false} loop className="relative w-full">
      <Popover open={open && q !== ''} onOpenChange={(next) => (next ? setOpen(true) : close())}>
        <PopoverAnchor asChild>
          <div ref={anchor} className="relative">
            <CommandPrimitive.Input
              data-slot="combobox-input"
              data-state={open && q !== '' ? 'open' : 'closed'}
              aria-invalid={invalid || undefined}
              aria-describedby={describedBy}
              autoComplete="off"
              spellCheck={false}
              maxLength={320}
              disabled={disabled}
              placeholder="Search name or email"
              value={query}
              onValueChange={(value) => {
                setQuery(value)
                setOpen(true)
                onInput?.()
              }}
              onClick={() => setOpen(true)}
              onKeyDown={(event) => event.key === 'Escape' && close()}
              className="h-8 w-full min-w-0 rounded-md border border-input bg-card pr-8 pl-2.5 text-[13px] text-foreground transition-[border-color,box-shadow] outline-none placeholder:text-muted-foreground hover:border-muted-foreground/40 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:border-border disabled:bg-muted disabled:text-muted-foreground aria-invalid:border-crit aria-invalid:ring-3 aria-invalid:ring-crit/20 data-open:border-ring data-open:ring-3 data-open:ring-ring/50"
            />
            <ChevronDownIcon className="pointer-events-none absolute top-1/2 right-2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          </div>
        </PopoverAnchor>
        <PopoverContent
          align="start"
          className="w-(--radix-popover-trigger-width) gap-0 rounded-[16px] border p-0 shadow-[0_0_0_0.5px_var(--border),0_8px_16px_-4px_#0000001f] ring-0"
          onOpenAutoFocus={(event) => event.preventDefault()}
          onInteractOutside={(event) => {
            if (anchor.current?.contains(event.target as Node)) event.preventDefault()
          }}
        >
          <CommandPrimitive.List
            aria-label="Users"
            className="max-h-72 overflow-y-auto outline-none"
          >
            {rows.length > 0 && (
              <div className="p-1">
                {rows.map((user) => {
                  const why = blocked(user)
                  return (
                    <CommandPrimitive.Item
                      key={user.email}
                      value={user.email}
                      disabled={why !== null}
                      onSelect={() => {
                        onPick(user)
                        setQuery(keepPicked ? user.email : '')
                        close()
                      }}
                      className="min-h-7 cursor-default rounded-[12px] px-2 py-1 text-[13px] outline-hidden select-none data-selected:bg-accent data-disabled:pointer-events-none data-disabled:text-muted-foreground"
                    >
                      <span className="block min-w-0 truncate">
                        <Highlight text={user.name || user.email} query={q} />
                        <span className="ml-2 font-mono text-xs font-normal text-muted-foreground">
                          <Highlight text={user.email} query={q} />
                          {why && ` · ${why}`}
                        </span>
                      </span>
                    </CommandPrimitive.Item>
                  )
                })}
              </div>
            )}
          </CommandPrimitive.List>
          {found && rows.length > 0 && (
            <p className="mx-1 border-t px-2 py-1.5 text-xs text-muted-foreground">
              {t('common.userSearch.matched', { count: found.total })}
              {found.total > rows.length &&
                ` · ${t('common.userSearch.shownOnly', { count: rows.length })}`}
            </p>
          )}
          {note && (
            <div className="px-3 py-2.5 text-[13px]">
              <p>{note}</p>
            </div>
          )}
        </PopoverContent>
      </Popover>
    </CommandPrimitive>
  )
}
