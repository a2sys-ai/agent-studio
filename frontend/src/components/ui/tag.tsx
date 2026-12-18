import * as React from 'react'
import { XIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'

// A tag color is a single hue. Surface, text and border
// lightness are fixed per theme, so contrast holds for any hue.
const TAG_HUES = {
  blue: 255,
  teal: 195,
  green: 150,
  lime: 120,
  amber: 75,
  orange: 45,
  red: 20,
  pink: 350,
  violet: 295,
} as const

type TagColor = keyof typeof TAG_HUES | 'gray'

const HUE_CLASSES =
  'border-[oklch(0.86_0.06_var(--tag-h))] bg-[oklch(0.95_0.035_var(--tag-h))] text-[oklch(0.45_0.11_var(--tag-h))] dark:border-[oklch(0.4_0.07_var(--tag-h))] dark:bg-[oklch(0.27_0.045_var(--tag-h))] dark:text-[oklch(0.84_0.09_var(--tag-h))]'

function Tag({
  color = 'gray',
  hue,
  onRemove,
  className,
  style,
  children,
  ...props
}: React.ComponentProps<'span'> & {
  color?: TagColor
  hue?: number
  onRemove?: () => void
}) {
  const { t } = useTranslation()
  const h = hue ?? (color === 'gray' ? undefined : TAG_HUES[color])
  return (
    <span
      data-slot="tag"
      data-color={hue === undefined ? color : 'custom'}
      className={cn(
        'inline-flex h-5 items-center gap-1 rounded-[4px] border px-[5px] font-mono text-xs font-semibold tracking-wide whitespace-nowrap',
        h === undefined ? 'border-border bg-secondary text-muted-foreground' : HUE_CLASSES,
        className,
      )}
      style={h === undefined ? style : ({ ...style, '--tag-h': h } as React.CSSProperties)}
      {...props}
    >
      {children}
      {onRemove && (
        <button
          type="button"
          aria-label={t('common.tag.remove', { name: typeof children === 'string' ? children : '' }).trim()}
          onClick={onRemove}
          className="-mr-0.5 rounded-sm opacity-70 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          <XIcon className="size-3" />
        </button>
      )}
    </span>
  )
}

export { Tag, TAG_HUES, type TagColor }
