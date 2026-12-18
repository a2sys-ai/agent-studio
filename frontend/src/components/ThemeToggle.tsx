import { Moon, Sun } from 'lucide-react'

import { useTheme } from '@/hooks/useTheme'
import { cn } from '@/lib/utils'

export function ThemeToggle({ className }: { className?: string }) {
  const { theme, toggle } = useTheme()
  const dark = theme === 'dark'
  const Icon = dark ? Sun : Moon

  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
      className={cn(
        'ml-auto grid size-[30px] shrink-0 place-items-center rounded-lg border bg-panel-2 text-muted-foreground hover:border-input hover:text-foreground',
        className,
      )}
    >
      <Icon className="size-4" />
    </button>
  )
}
