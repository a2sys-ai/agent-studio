import { Info } from 'lucide-react'
import type { ReactNode } from 'react'

import { Tooltip } from '@/components/Tooltip'
import { FieldLabel } from '@/components/ui/field'

export function InfoTip({ text }: { text: string }) {
  return (
    <Tooltip label={text} className="max-w-60">
      <span
        tabIndex={0}
        data-info-tip
        role="img"
        aria-label={text}
        className="inline-flex cursor-help text-muted-foreground"
      >
        <Info className="size-3.5" />
      </span>
    </Tooltip>
  )
}

/**
 * Field label with its description tooltip.
 * The text below the field is only for errors and input-dependent state.
 */
export function TipLabel({
  htmlFor,
  id,
  tip,
  className,
  children,
}: {
  htmlFor?: string
  id?: string
  tip?: string
  className?: string
  children: ReactNode
}) {
  return (
    <div className="flex items-center gap-1.5">
      <FieldLabel htmlFor={htmlFor} id={id} className={className}>
        {children}
      </FieldLabel>
      {tip && <InfoTip text={tip} />}
    </div>
  )
}
