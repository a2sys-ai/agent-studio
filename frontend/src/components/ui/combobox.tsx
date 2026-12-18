import * as React from 'react'
import { Command as CommandPrimitive } from 'cmdk'
import { CheckIcon, ChevronDownIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover'

// Options with the same group gather under that heading;
// groups keep first-seen order, options keep the given order.
type ComboboxOption = { value: string; label: string; description?: string; disabled?: boolean; group?: string }

// Dialog's scroll lock listens on document and exempts only its content, but this list is portaled
// to body, so stop wheel and touchmove events before they reach document.
function keepScrollInside(node: HTMLElement | null) {
  if (!node) return
  const stop = (e: Event) => e.stopPropagation()
  node.addEventListener('wheel', stop)
  node.addEventListener('touchmove', stop)
  return () => {
    node.removeEventListener('wheel', stop)
    node.removeEventListener('touchmove', stop)
  }
}

function groupOptions(options: ComboboxOption[]) {
  const groups = new Map<string, ComboboxOption[]>([['', []]])
  for (const o of options) {
    const key = o.group ?? ''
    const list = groups.get(key)
    if (list) list.push(o)
    else groups.set(key, [o])
  }
  return [...groups].filter(([, list]) => list.length > 0)
}

function Highlight({ text, query }: { text: string; query: string }) {
  const at = query ? text.toLowerCase().indexOf(query) : -1
  if (at < 0) return text
  return (
    <>
      {text.slice(0, at)}
      <mark className="rounded-[2px] bg-primary-weak px-px text-foreground">{text.slice(at, at + query.length)}</mark>
      {text.slice(at + query.length)}
    </>
  )
}

// Shows the picked label while closed; typing filters by the text.
function Combobox({
  options,
  value,
  onValueChange,
  placeholder,
  empty,
  className,
  'aria-label': ariaLabel,
  'aria-invalid': ariaInvalid,
  id,
  disabled,
}: {
  options: ComboboxOption[]
  value: string | null
  onValueChange: (value: string) => void
  placeholder?: string
  empty?: (query: string) => React.ReactNode
  className?: string
  'aria-label'?: string
  'aria-invalid'?: boolean
  id?: string
  disabled?: boolean
}) {
  const { t } = useTranslation()
  const [open, setOpen] = React.useState(false)
  const [query, setQuery] = React.useState<string | null>(null)
  const anchorRef = React.useRef<HTMLDivElement>(null)
  const selected = options.find((o) => o.value === value)
  const q = (query ?? '').trim().toLowerCase()
  const matches = q
    ? options.filter(
        (o) =>
          o.label.toLowerCase().includes(q) ||
          o.description?.toLowerCase().includes(q) ||
          o.group?.toLowerCase().includes(q),
      )
    : options

  const close = () => {
    setOpen(false)
    setQuery(null)
  }

  const item = (o: ComboboxOption) => (
    <CommandPrimitive.Item
      key={o.value}
      value={o.value}
      disabled={o.disabled}
      onSelect={() => {
        onValueChange(o.value)
        close()
      }}
      className="grid cursor-default grid-cols-[1rem_minmax(0,1fr)] items-center gap-2 min-h-7 rounded-[12px] px-2 py-1 text-[13px] outline-hidden select-none data-disabled:pointer-events-none data-disabled:text-muted-foreground data-selected:bg-accent"
    >
      <span className="flex size-4 items-center justify-center">
        {o.value === value && <CheckIcon className="size-3.5 text-primary" strokeWidth={2.5} />}
      </span>
      <span className={cn('min-w-0 truncate', o.value === value && 'font-medium')}>
        <Highlight text={o.label} query={q} />
        {o.description && (
          <span className="ml-2 font-mono text-xs font-normal text-muted-foreground">
            <Highlight text={o.description} query={q} />
          </span>
        )}
      </span>
    </CommandPrimitive.Item>
  )

  return (
    <CommandPrimitive shouldFilter={false} loop className={cn('relative w-full', className)}>
      <Popover open={open} onOpenChange={(next) => (next ? setOpen(true) : close())}>
        <PopoverAnchor asChild>
          <div ref={anchorRef} className="relative">
            <CommandPrimitive.Input
              id={id}
              data-slot="combobox-input"
              data-state={open ? 'open' : 'closed'}
              aria-label={ariaLabel}
              aria-invalid={ariaInvalid}
              disabled={disabled}
              placeholder={placeholder}
              value={query ?? selected?.label ?? ''}
              onValueChange={(v) => {
                setQuery(v)
                setOpen(true)
              }}
              onFocus={() => setOpen(true)}
              onClick={() => setOpen(true)}
              onKeyDown={(e) => e.key === 'Escape' && close()}
              className="h-8 w-full min-w-0 rounded-md border border-input bg-card pr-8 pl-2.5 text-[13px] text-foreground transition-[border-color,box-shadow] outline-none placeholder:text-muted-foreground hover:border-muted-foreground/40 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:border-border disabled:bg-muted disabled:text-muted-foreground data-open:border-ring data-open:ring-3 data-open:ring-ring/50 aria-invalid:border-crit aria-invalid:ring-3 aria-invalid:ring-crit/20"
            />
            <ChevronDownIcon className="pointer-events-none absolute top-1/2 right-2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          </div>
        </PopoverAnchor>
        <PopoverContent
          ref={keepScrollInside}
          align="start"
          className="w-(--radix-popover-trigger-width) gap-0 rounded-[16px] shadow-[0_0_0_0.5px_var(--border),0_8px_16px_-4px_#0000001f] border p-0 ring-0"
          onOpenAutoFocus={(e) => e.preventDefault()}
          onInteractOutside={(e) => {
            if (anchorRef.current?.contains(e.target as Node)) e.preventDefault()
          }}
        >
          <CommandPrimitive.List className="max-h-72 overflow-y-auto overscroll-contain p-1 outline-none">
            {groupOptions(matches).map(([group, list]) =>
              group ? (
                <CommandPrimitive.Group
                  key={group}
                  heading={<Highlight text={group} query={q} />}
                  className="not-first:mt-1 **:[[cmdk-group-heading]]:truncate **:[[cmdk-group-heading]]:px-2 **:[[cmdk-group-heading]]:pt-1.5 **:[[cmdk-group-heading]]:pb-1 **:[[cmdk-group-heading]]:text-xs **:[[cmdk-group-heading]]:font-medium **:[[cmdk-group-heading]]:text-muted-foreground"
                >
                  {list.map(item)}
                </CommandPrimitive.Group>
              ) : (
                <React.Fragment key="">{list.map(item)}</React.Fragment>
              ),
            )}
          </CommandPrimitive.List>
          {q && matches.length > 0 && (
            <p className="mx-1 border-t px-2 py-1.5 text-xs text-muted-foreground">{t('common.combobox.matchCount', { count: matches.length })}</p>
          )}
          {q && matches.length === 0 && (
            <div className="px-3 py-2.5 text-[13px]">
              {empty ? empty(query ?? '') : <p>{t('common.combobox.noMatch', { query })}</p>}
            </div>
          )}
        </PopoverContent>
      </Popover>
    </CommandPrimitive>
  )
}

export { Combobox, type ComboboxOption }
