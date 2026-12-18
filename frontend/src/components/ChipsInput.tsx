import { XIcon } from 'lucide-react'

import { Tag, type TagColor } from '@/components/ui/tag'
import { cn } from '@/lib/utils'

/**
 * Chips input built from Tag and input.
 * The caller holds the typed text so it can be restored when saving fails.
 */
export function ChipsInput({
  id,
  label,
  values,
  draft,
  onDraftChange,
  onAdd,
  onRemove,
  removeLabel,
  disabled = false,
  invalid = false,
  placeholder,
  maxLength,
  describedBy,
  color = 'blue',
  compact = false,
}: {
  id: string
  label: string
  values: string[]
  draft: string
  onDraftChange: (draft: string) => void
  onAdd: () => void
  onRemove: (value: string) => void
  removeLabel: (value: string) => string
  /** Blocks adding and removing chips; typing still works */
  disabled?: boolean
  invalid?: boolean
  placeholder?: string
  maxLength?: number
  describedBy?: string
  color?: TagColor
  /** Tighter spacing; the default matches Workflows */
  compact?: boolean
}) {
  return (
    <div
      aria-invalid={invalid || undefined}
      className={cn(
        'flex min-h-8 flex-wrap items-center rounded-md border border-input bg-card py-1 transition-[border-color,box-shadow] focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50 aria-invalid:border-crit aria-invalid:ring-3 aria-invalid:ring-crit/20',
        compact ? 'gap-1 px-1' : 'gap-1.5 px-1.5',
      )}
    >
      {values.map((value) => (
        <Tag key={value} color={color}>
          {value}
          <button
            type="button"
            aria-label={removeLabel(value)}
            disabled={disabled}
            onClick={() => onRemove(value)}
            className="-mr-0.5 rounded-sm opacity-70 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-40"
          >
            <XIcon className="size-3" />
          </button>
        </Tag>
      ))}
      <input
        id={id}
        aria-label={label}
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
        value={draft}
        onChange={(event) => onDraftChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== 'Enter') return
          event.preventDefault()
          if (event.nativeEvent.isComposing || disabled) return
          onAdd()
        }}
        maxLength={maxLength}
        placeholder={values.length === 0 ? placeholder : undefined}
        autoComplete="off"
        spellCheck={false}
        className={cn(
          'min-w-36 flex-1 bg-transparent text-[13px] text-foreground outline-none placeholder:text-muted-foreground',
          compact ? 'h-[22px] px-1.5' : 'h-6 px-2.5',
        )}
      />
    </div>
  )
}
