import { DialogContent as BaseDialogContent } from '@/components/ui/dialog'
import { cn } from '@/lib/utils'

export {
  Dialog,
  DialogClose,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogImpact,
  DialogImpactRow,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'

const TABBABLE =
  'a[href], button:not(:disabled), input:not(:disabled, [type=hidden]), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'

export function DialogContent({
  className,
  onEscapeKeyDown,
  onOpenAutoFocus,
  ...props
}: React.ComponentProps<typeof BaseDialogContent>) {
  return (
    <BaseDialogContent
      onOpenAutoFocus={(event) => {
        onOpenAutoFocus?.(event)
        if (event.defaultPrevented) return
        // If the first tab stop is an info icon next to a label, its tooltip would cover the title.
        const candidates = [
          ...(event.currentTarget as HTMLElement).querySelectorAll<HTMLElement>(TABBABLE),
        ]
        if (!candidates[0]?.hasAttribute('data-info-tip')) return
        const field = candidates.find((el) => !el.hasAttribute('data-info-tip'))
        if (!field) return
        event.preventDefault()
        field.focus({ preventScroll: true })
        if (field instanceof HTMLInputElement) field.select()
      }}
      onEscapeKeyDown={(event) => {
        onEscapeKeyDown?.(event)
        // Escape that cancels IME composition must not close the dialog.
        // Radix's dismissable layer checks only the key, not isComposing.
        if (event.isComposing) event.preventDefault()
      }}
      // Callers set padding and layout and widen with w- only.
      // The defaults sm:max-w-[28rem], p-5 and grid gap-4 would cap wide dialogs at 448px.
      className={cn(
        'block w-[min(28rem,calc(100vw-2rem))] max-w-none gap-0 overflow-hidden p-0 sm:max-w-none',
        className,
      )}
      {...props}
    />
  )
}
