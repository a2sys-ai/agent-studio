import * as React from 'react'
import { ChevronDownIcon, XIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'
import { Popover, PopoverAnchor, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { MultiSelectList, type MultiSelectOption } from '@/components/ui/multi-select'

// sm is for use inside tables. Shows the name for one value, a count for more.
function Filter({
  label,
  options,
  value,
  onValueChange,
  size = 'default',
  allLabel = 'All',
  className,
}: {
  label: string
  options: MultiSelectOption[]
  value: string[]
  onValueChange: (value: string[]) => void
  size?: 'default' | 'sm'
  allLabel?: string
  className?: string
}) {
  const { t } = useTranslation()
  const listRef = React.useRef<HTMLDivElement>(null)
  const triggerRef = React.useRef<HTMLButtonElement>(null)
  const active = value.length > 0
  const shown =
    value.length === 1 ? (options.find((o) => o.value === value[0])?.label ?? value[0]) : t('common.filter.count', { count: value.length })
  return (
    <Popover>
      <PopoverAnchor asChild>
        <span
          data-slot="filter"
          data-size={size}
          data-active={active}
          className={cn(
            'group/filter inline-flex shrink-0 items-stretch rounded-md border whitespace-nowrap has-[:focus-visible]:border-ring has-[:focus-visible]:ring-3 has-[:focus-visible]:ring-ring/50',
            size === 'sm' ? 'h-7 text-xs' : 'h-8 text-[13px]',
            active
              ? 'border-primary-line bg-primary-weak'
              : 'border-btn-line bg-card has-[button:hover]:bg-secondary',
            className,
          )}
        >
          <PopoverTrigger
            ref={triggerRef}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-[inherit] outline-none',
              size === 'sm' ? 'pl-2.5' : 'pl-3',
              active ? 'pr-1' : size === 'sm' ? 'pr-1.5' : 'pr-2',
            )}
          >
            <span className="text-muted-foreground">{label}</span>
            {active ? shown : allLabel}
            <ChevronDownIcon className="size-3.5 text-muted-foreground" />
          </PopoverTrigger>
          {active && (
            <button
              type="button"
              aria-label={t('common.filter.clear', { label })}
              onClick={() => {
                // This button disappears when the value is empty, so
                // move focus to the trigger before it drops to body
                triggerRef.current?.focus()
                onValueChange([])
              }}
              className="inline-flex items-center rounded-r-[inherit] border-l border-primary-line px-1.5 text-muted-foreground outline-none hover:text-foreground"
            >
              <XIcon className="size-3" />
            </button>
          )}
        </span>
      </PopoverAnchor>
      <PopoverContent
        align="start"
        className="w-56 gap-0 rounded-[16px] shadow-[0_0_0_0.5px_var(--border),0_8px_16px_-4px_#0000001f] border p-0 ring-0"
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

export { Filter }
