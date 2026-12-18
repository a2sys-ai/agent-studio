import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

/** Radix SelectItem cannot use an empty string value, so "no filter" maps to this. */
const ALL = '__all__'

/** For filters whose shown label differs from the value; a string means both are the same. */
export type FilterOption = string | { value: string; label: string }

/** Labelled select for list filters; the value '' means All. */
export function FilterSelect({
  label,
  value,
  onChange,
  options,
  allLabel = 'All',
}: {
  label: string
  value: string
  onChange: (value: string) => void
  options: readonly FilterOption[]
  /** Label of the value '' */
  allLabel?: string
}) {
  const items = options.map((option) =>
    typeof option === 'string' ? { value: option, label: option } : option,
  )

  return (
    <label className="flex items-center gap-1.5 text-[12.5px] text-muted-foreground">
      {label}
      <Select value={value || ALL} onValueChange={(next) => onChange(next === ALL ? '' : next)}>
        <SelectTrigger
          size="sm"
          aria-label={label}
          className="w-fit max-w-56 bg-muted data-[size=sm]:text-[13px]"
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ALL}>{allLabel}</SelectItem>
          {items.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </label>
  )
}
