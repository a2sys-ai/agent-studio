import {
  Tooltip as TooltipRoot,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'

/**
 * Name tag or description on hover and keyboard focus; `\n` in a string label breaks the line.
 * Rendered in a portal so a horizontally scrolling container such as a table does not clip it.
 */
export function Tooltip({
  label,
  className,
  children,
}: {
  label: React.ReactNode
  className?: string
  children: React.ReactNode
}) {
  return (
    <TooltipProvider>
      <TooltipRoot>
        <TooltipTrigger asChild>{children}</TooltipTrigger>
        <TooltipContent className={cn('break-keep whitespace-pre-line', className)}>
          {label}
        </TooltipContent>
      </TooltipRoot>
    </TooltipProvider>
  )
}
