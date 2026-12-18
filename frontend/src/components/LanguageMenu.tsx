import { Globe } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { LANGUAGES, nativeName, setLanguage, type Language } from '@/i18n'
import { cn } from '@/lib/utils'

export function LanguageMenu({ className }: { className?: string }) {
  const { t, i18n } = useTranslation()
  const current = i18n.resolvedLanguage as Language
  // Shown on the button so the current language is visible without opening the menu.
  const code = current.toUpperCase()

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={t('common.languageMenu.current', { language: nativeName(current), code })}
          className={cn(
            'flex h-[30px] shrink-0 items-center gap-1.5 rounded-lg border bg-panel-2 px-2 text-xs font-medium text-muted-foreground hover:border-input hover:text-foreground',
            className,
          )}
        >
          <Globe className="size-4" />
          {code}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuRadioGroup
          value={i18n.resolvedLanguage}
          onValueChange={(value) => setLanguage(value as Language)}
        >
          {LANGUAGES.map((language) => (
            <DropdownMenuRadioItem
              key={language}
              value={language}
              lang={language}
              className="data-[state=checked]:font-medium data-[state=checked]:text-primary"
            >
              {nativeName(language)}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
