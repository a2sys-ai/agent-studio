import type { ReactNode } from 'react'

import { TipLabel } from '@/components/InfoTip'
import { Field as UiField, FieldDescription } from '@/components/ui/field'
import { cn } from '@/lib/utils'

/**
 * One form field: label, control and text below. The field description goes in `tip`.
 * `hint` is only for state that changes with errors or input.
 */
export function Field({
  label,
  htmlFor,
  tip,
  hint,
  hintTone,
  children,
}: {
  label: string
  htmlFor: string
  tip?: string
  hint?: string
  hintTone?: 'ok' | 'error'
  children: ReactNode
}) {
  return (
    <UiField className="mb-5">
      <TipLabel htmlFor={htmlFor} tip={tip}>
        {label}
      </TipLabel>
      {children}
      {hint && (
        <FieldDescription
          className={cn(hintTone === 'ok' && 'text-good', hintTone === 'error' && 'text-crit')}
        >
          {hint}
        </FieldDescription>
      )}
    </UiField>
  )
}
