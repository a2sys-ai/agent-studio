import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'

/**
 * Multi-select of tasks in this version. Submit stays locked with nothing selected.
 */
export function TaskPicker({
  id,
  tasks,
  selected,
  onChange,
  loading,
  failed,
  disabled = false,
  unavailable,
  fill = false,
  className,
}: {
  /** Target of the outer label; the search input takes focus first. */
  id: string
  tasks: string[]
  selected: string[]
  onChange: (selected: string[]) => void
  loading: boolean
  failed: boolean
  /** The chosen taskset fixes the list, so it cannot be changed; search stays open. */
  disabled?: boolean
  /**
   * Tasks shown but not selectable because another field already took them; Select all skips them.
   */
  unavailable?: ReadonlySet<string>
  /** Fill the container; for a whole panel rather than one form field. */
  fill?: boolean
  className?: string
}) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const needle = query.trim().toLowerCase()
  const shown = tasks.filter((task) => task.toLowerCase().includes(needle))
  // A version can have about 10,000 tasks; scanning
  // an array per row would make rendering quadratic.
  const chosen = useMemo(() => new Set(selected), [selected])

  const toggle = (task: string) =>
    onChange(chosen.has(task) ? selected.filter((name) => name !== task) : [...selected, task])

  return (
    <div
      className={cn(
        'rounded-lg border border-input bg-muted focus-within:border-primary',
        fill && 'flex h-full min-h-0 flex-col',
        className,
      )}
    >
      <div className="flex items-center gap-2 border-b px-2 py-1.5">
        <input
          id={id}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={t('common.taskPicker.search')}
          aria-label={t('common.taskPicker.search')}
          className="min-w-0 flex-1 bg-transparent px-1 font-mono text-[12.5px] outline-none"
        />
        <button
          type="button"
          // With a search filter on, add only visible tasks;
          // adding hidden ones would submit a far bigger run.
          onClick={() =>
            onChange([
              ...new Set([...selected, ...shown.filter((task) => !unavailable?.has(task))]),
            ])
          }
          disabled={disabled}
          className="rounded-md px-1.5 py-0.5 text-[11.5px] font-semibold text-primary hover:bg-accent disabled:text-subtle disabled:hover:bg-transparent"
        >
          Select all
        </button>
        <button
          type="button"
          onClick={() => onChange([])}
          disabled={disabled}
          className="rounded-md px-1.5 py-0.5 text-[11.5px] font-semibold text-primary hover:bg-accent disabled:text-subtle disabled:hover:bg-transparent"
        >
          Clear
        </button>
      </div>

      <div className={cn('overflow-y-auto p-1', fill ? 'min-h-0 flex-1' : 'max-h-47')}>
        {shown.map((task) => {
          const off = disabled || unavailable?.has(task)
          return (
            <label
              key={task}
              className={cn(
                'flex items-center gap-2 rounded-md px-1.5 py-1 font-mono text-[12.5px]',
                off ? 'text-muted-foreground' : 'cursor-pointer hover:bg-accent',
                unavailable?.has(task) && 'text-subtle line-through',
              )}
            >
              <input
                type="checkbox"
                checked={chosen.has(task)}
                onChange={() => toggle(task)}
                disabled={off}
                className="size-3.5 shrink-0 accent-primary"
              />
              <span className="truncate">{task}</span>
            </label>
          )
        })}

        {shown.length === 0 && (
          <p className="px-2 py-4 text-center text-[11.5px] text-subtle">
            {loading
              ? t('common.taskPicker.loading')
              : failed
                ? t('common.taskPicker.loadFailed')
                : tasks.length
                  ? t('common.taskPicker.noMatch')
                  : t('common.taskPicker.empty')}
          </p>
        )}
      </div>
    </div>
  )
}
