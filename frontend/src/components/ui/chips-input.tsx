import * as React from 'react'

import { cn } from '@/lib/utils'
import { Tag } from '@/components/ui/tag'

function ChipsInput({
  value,
  onValueChange,
  max = Infinity,
  disabled = false,
  readOnly = false,
  busy = false,
  placeholder,
  className,
  ref,
  onKeyDown,
  ...props
}: Omit<React.ComponentProps<'input'>, 'value' | 'defaultValue' | 'onChange'> & {
  value: string[]
  onValueChange: (value: string[]) => void
  max?: number
  /** Blocks only adding and removing; the input keeps focus and typed text */
  busy?: boolean
}) {
  const [draft, setDraft] = React.useState('')
  const inputRef = React.useRef<HTMLInputElement>(null)
  const locked = disabled || readOnly

  // A new function per render would make React detach and reattach the ref on every keystroke.
  const setRef = React.useCallback(
    (node: HTMLInputElement | null) => {
      inputRef.current = node
      if (typeof ref === 'function') {
        const cleanup = ref(node)
        // When a cleanup is returned, React calls it on detach instead of setRef(null).
        if (typeof cleanup === 'function')
          return () => {
            inputRef.current = null
            cleanup()
          }
      } else if (ref) ref.current = node
    },
    [ref],
  )

  // Keep a rejected word in the input so it can be corrected.
  const add = () => {
    const chip = draft.trim()
    if (!chip || value.includes(chip) || value.length >= max) return
    setDraft('')
    onValueChange([...value, chip])
  }

  return (
    <div
      data-slot="chips-input"
      data-disabled={disabled || undefined}
      data-readonly={(readOnly && !disabled) || undefined}
      aria-busy={busy || undefined}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          e.preventDefault()
          inputRef.current?.focus()
        }
      }}
      className={cn(
        'flex min-h-8 w-full min-w-0 cursor-text flex-wrap items-center gap-1 rounded-md border border-input bg-card px-1 py-[4px] text-[13px] transition-[border-color,box-shadow] hover:border-muted-foreground/40 focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50 has-aria-invalid:border-crit has-aria-invalid:ring-3 has-aria-invalid:ring-crit/20 data-disabled:cursor-not-allowed data-disabled:border-border data-disabled:bg-muted data-disabled:text-muted-foreground data-readonly:border-border data-readonly:bg-panel-2',
        className,
      )}
    >
      {value.map((chip) => (
        <Tag
          key={chip}
          onRemove={
            locked
              ? undefined
              : () => {
                  if (busy) return
                  onValueChange(value.filter((c) => c !== chip))
                  // The clicked x disappears, so move focus to the input.
                  inputRef.current?.focus()
                }
          }
        >
          {chip}
        </Tag>
      ))}
      <input
        autoComplete="off"
        spellCheck={false}
        {...props}
        ref={setRef}
        value={draft}
        disabled={disabled}
        readOnly={readOnly}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          onKeyDown?.(e)
          if (e.defaultPrevented || e.key !== 'Enter') return
          e.preventDefault()
          // Ignore the Enter that commits IME composition
          // (isComposing, keyCode 229) so half a word is not added.
          if (e.nativeEvent.isComposing || e.keyCode === 229 || locked || busy) return
          add()
        }}
        placeholder={value.length === 0 ? placeholder : undefined}
        className={cn(
          'h-[22px] min-w-24 flex-1 bg-transparent px-1.5 text-[13px] text-foreground outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed',
          // Keep a disabled field from leaving an empty input row under the chips.
          locked && value.length > 0 && 'min-w-0 px-0',
        )}
      />
    </div>
  )
}

export { ChipsInput }
