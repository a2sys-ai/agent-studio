import * as React from 'react'
import { SearchIcon, XIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/lib/utils'
import { Input } from '@/components/ui/input'

// className applies to the outer width. With onClear, a clear button shows while there is a value.
function SearchInput({ className, onClear, ...props }: React.ComponentProps<'input'> & { onClear?: () => void }) {
  const { t } = useTranslation()
  const showClear = onClear && props.value !== undefined && props.value !== ''
  return (
    <div data-slot="search-input" className={cn('relative w-60 max-w-full', className)}>
      <SearchIcon
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
      />
      <Input type="search" className={cn('pl-8 [&::-webkit-search-cancel-button]:hidden', showClear && 'pr-8')} {...props} />
      {showClear && (
        <button
          type="button"
          aria-label={t('common.searchInput.clear')}
          onClick={onClear}
          className="absolute top-1/2 right-1.5 inline-flex size-5 -translate-y-1/2 items-center justify-center rounded-[4px] text-muted-foreground outline-none hover:bg-secondary hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50"
        >
          <XIcon className="size-3" />
        </button>
      )}
    </div>
  )
}

export { SearchInput }
