import * as React from 'react'
import { Command as CommandPrimitive } from 'cmdk'
import { CheckIcon, ChevronDownIcon, XIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'

type MultiSelectOption = { value: string; label: string; count?: number; disabled?: boolean }

// Checkbox list with an 'n selected · Clear' row below; Filter's dropdown uses it too.
function MultiSelectList({
  options,
  value,
  onValueChange,
  className,
  ...props
}: Omit<React.ComponentProps<typeof CommandPrimitive>, 'value' | 'onValueChange'> & {
  options: MultiSelectOption[]
  value: string[]
  onValueChange: (value: string[]) => void
}) {
  const { t } = useTranslation()
  const toggle = (v: string) => onValueChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v])
  return (
    <CommandPrimitive
      data-slot="multi-select-list"
      tabIndex={-1}
      className={cn('flex flex-col outline-none', className)}
      {...props}
    >
      <CommandPrimitive.List className="max-h-72 overflow-y-auto p-1 outline-none">
        {options.map((o) => {
          const checked = value.includes(o.value)
          return (
            <CommandPrimitive.Item
              key={o.value}
              value={o.value}
              disabled={o.disabled}
              onSelect={() => toggle(o.value)}
              data-checked={checked}
              aria-checked={checked}
              className="group/option flex cursor-default items-center gap-2 min-h-7 rounded-[12px] px-2 py-1 text-[13px] outline-hidden select-none data-disabled:pointer-events-none data-disabled:text-muted-foreground data-selected:bg-accent"
            >
              <span
                aria-hidden="true"
                className="flex size-4 shrink-0 items-center justify-center rounded-[4px] border border-input bg-card text-primary-foreground group-data-[checked=true]/option:border-primary group-data-[checked=true]/option:bg-primary"
              >
                {checked && <CheckIcon className="size-3" strokeWidth={3} />}
              </span>
              <span className="min-w-0 flex-1 truncate">{o.label}</span>
              {o.count !== undefined && (
                <span className="font-mono text-xs text-muted-foreground tabular-nums">{o.count}</span>
              )}
            </CommandPrimitive.Item>
          )
        })}
      </CommandPrimitive.List>
      <div className="mx-1 flex items-center justify-between border-t px-2 py-1.5 text-xs">
        <span className="text-muted-foreground">{t('common.multiSelect.selected', { count: value.length })}</span>
        <button
          type="button"
          disabled={value.length === 0}
          onClick={() => onValueChange([])}
          className="rounded-[4px] font-medium text-primary outline-none hover:underline focus-visible:ring-3 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:text-muted-foreground"
        >
          Clear
        </button>
      </div>
    </CommandPrimitive>
  )
}

const CHIP = 'inline-flex h-5 items-center gap-1 rounded-[4px] border bg-muted pl-1.5 font-mono text-xs'

function MultiSelect({
  options,
  value,
  onValueChange,
  placeholder,
  maxChips = 2,
  className,
  ...props
}: Omit<React.ComponentProps<typeof PopoverTrigger>, 'value'> & {
  options: MultiSelectOption[]
  value: string[]
  onValueChange: (value: string[]) => void
  placeholder?: React.ReactNode
  maxChips?: number
}) {
  const listRef = React.useRef<HTMLDivElement>(null)
  const picked = value.map((v) => options.find((o) => o.value === v)).filter((o) => o !== undefined)
  const shown = picked.slice(0, maxChips)
  return (
    <Popover>
      <PopoverTrigger
        data-slot="multi-select-trigger"
        className={cn(
          'flex min-h-8 w-full min-w-0 items-center gap-1 rounded-md border border-input bg-card py-1 pr-2 pl-1.5 text-left text-[13px] transition-[border-color,box-shadow] outline-none hover:border-muted-foreground/40 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:border-border disabled:bg-muted disabled:text-muted-foreground aria-invalid:border-crit aria-invalid:ring-3 aria-invalid:ring-crit/20 data-open:border-ring data-open:ring-3 data-open:ring-ring/50',
          className,
        )}
        {...props}
      >
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-1">
          {picked.length === 0 && <span className="pl-1 text-muted-foreground">{placeholder}</span>}
          {shown.map((o) => (
            <span key={o.value} className={CHIP}>
              {o.label}
              <span
                aria-hidden="true"
                className="rounded-[3px] pr-1 text-muted-foreground hover:text-foreground"
                onClick={(e) => {
                  e.stopPropagation()
                  onValueChange(value.filter((v) => v !== o.value))
                }}
              >
                <XIcon className="size-3" />
              </span>
            </span>
          ))}
          {picked.length > maxChips && (
            <span className="text-xs text-muted-foreground">+{picked.length - maxChips}</span>
          )}
        </span>
        <ChevronDownIcon className="size-3.5 shrink-0 text-muted-foreground" />
      </PopoverTrigger>
      <PopoverContent
        align="start"
        className="w-(--radix-popover-trigger-width) min-w-48 gap-0 rounded-[16px] shadow-[0_0_0_0.5px_var(--border),0_8px_16px_-4px_#0000001f] border p-0 ring-0"
        onOpenAutoFocus={(e) => {
          e.preventDefault()
          listRef.current?.focus()
        }}
      >
        <MultiSelectList ref={listRef} options={options} value={value} onValueChange={onValueChange} />
      </PopoverContent>
    </Popover>
  )
}

export { MultiSelect, MultiSelectList, type MultiSelectOption }
