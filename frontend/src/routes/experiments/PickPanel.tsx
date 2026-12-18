import { Plus, Search } from 'lucide-react'
import { useState, type WheelEvent as ReactWheelEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { cn } from '@/lib/utils'

export type PickItem = { id: string; name: string; description: string }

/**
 * `+ Add agents` / `+ Add models` button and its picker; checks apply only on Apply or Enter.
 * `onApply` gets the old order minus unchecked items plus new picks in check order.
 */
export function PickPanel({
  noun,
  items,
  selected,
  onApply,
  typed,
}: {
  /** Plural noun for the button and filter: `agents`, `models`. */
  noun: string
  items: PickItem[]
  selected: string[]
  onApply: (next: string[]) => void
  /** Value to add as typed when nothing matches the filter, such as a `provider/model` entry. */
  typed?: (query: string) => string | null
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<string[] | null>(null)
  const [query, setQuery] = useState('')
  const open = draft !== null
  const ticked = draft ?? selected
  const q = query.trim().toLowerCase()
  const shown = items.filter(
    (item) => !q || `${item.name} ${item.description}`.toLowerCase().includes(q),
  )

  const close = () => {
    setDraft(null)
    setQuery('')
  }
  const apply = (list = draft) => {
    if (!list) return
    onApply([
      ...selected.filter((id) => list.includes(id)),
      ...list.filter((id) => !selected.includes(id)),
    ])
    close()
  }
  // Value to add directly when nothing matches; the button and Enter add the same value.
  const typedValue = shown.length === 0 ? (typed?.(query.trim()) ?? null) : null
  const tick = (id: string) =>
    setDraft((current) => {
      const list = current ?? selected
      return list.includes(id) ? list.filter((x) => x !== id) : [...list, id]
    })

  return (
    <Popover open={open} onOpenChange={(next) => (next ? setDraft(selected) : close())}>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="justify-self-start text-muted-foreground"
        >
          <Plus />
          Add {noun}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        aria-label={`Add ${noun}`}
        className="w-[min(420px,calc(100vw-2rem))] gap-0 rounded-md border p-0 ring-0"
      >
        <div className="border-b p-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              aria-label={`Filter ${noun}`}
              placeholder={`Filter ${noun}`}
              autoComplete="off"
              spellCheck={false}
              className="h-8 w-full min-w-0 rounded-lg border border-input bg-card pr-2.5 pl-8 text-[13px] outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key !== 'Enter' || event.nativeEvent.isComposing) return
                event.preventDefault()
                // Add and apply the typed value, so it is kept even without clicking the button.
                if (typedValue && !ticked.includes(typedValue)) apply([...ticked, typedValue])
                else apply()
              }}
            />
          </div>
        </div>
        <div
          role="listbox"
          onWheel={scrollBlockedList}
          aria-multiselectable="true"
          aria-label={noun}
          className="max-h-72 overflow-y-auto p-1"
        >
          {shown.length === 0 ? (
            typedValue ? (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => {
                  if (!ticked.includes(typedValue)) tick(typedValue)
                  setQuery('')
                }}
              >
                {t('experiments.pickPanel.addTyped', { value: query.trim() })}
              </Button>
            ) : (
              <p className="px-2 py-1.5 text-[13px] text-muted-foreground">
                {t('experiments.pickPanel.noMatch', { noun })}
              </p>
            )
          ) : (
            shown.map((item) => {
              const on = ticked.includes(item.id)
              return (
                <div
                  key={item.id}
                  role="option"
                  aria-selected={on}
                  className="grid cursor-default grid-cols-[1rem_minmax(0,1fr)] items-center gap-2 rounded-[4px] px-2 py-1.5 text-[13px] select-none hover:bg-accent"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => tick(item.id)}
                >
                  <Checkbox
                    checked={on}
                    tabIndex={-1}
                    aria-hidden
                    className="pointer-events-none"
                  />
                  <span className={cn('min-w-0 truncate', on && 'font-medium')}>
                    {item.name}
                    <span className="ml-2 font-mono text-xs font-normal text-muted-foreground">
                      {item.description}
                    </span>
                  </span>
                </div>
              )
            })
          )}
        </div>
        <div className="flex items-center justify-between gap-2 border-t px-3 py-2">
          <span className="text-xs text-muted-foreground">{ticked.length} selected</span>
          <Button type="button" size="sm" onClick={() => apply()}>
            Apply
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  )
}

/**
 * A portaled panel sits outside the Dialog's scroll-lock exemption, so the lock blocks its wheel.
 * After dispatch, scroll the list by hand when the wheel was blocked.
 */
function scrollBlockedList(event: ReactWheelEvent<HTMLDivElement>) {
  const list = event.currentTarget
  const native = event.nativeEvent
  // deltaMode 1 is lines (Firefox mouse wheel), treated as about one row each;
  // 2 is pages, moved by the list height.
  const unit =
    native.deltaMode === WheelEvent.DOM_DELTA_LINE
      ? 32
      : native.deltaMode === WheelEvent.DOM_DELTA_PAGE
        ? list.clientHeight
        : 1
  const delta = native.deltaY * unit
  setTimeout(() => {
    if (native.defaultPrevented) list.scrollTop += delta
  })
}
