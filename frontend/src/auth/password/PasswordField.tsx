import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'

export function PasswordField({
  id,
  label,
  value,
  onChange,
  autoComplete,
  error,
  rule,
  autoFocus,
}: {
  id: string
  label: string
  value: string
  onChange: (next: string) => void
  autoComplete: 'current-password' | 'new-password'
  error?: string
  rule?: string
  autoFocus?: boolean
}) {
  return (
    <Field>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <Input
        id={id}
        type="password"
        autoComplete={autoComplete}
        autoFocus={autoFocus}
        aria-invalid={!!error || undefined}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      {error ? (
        <p role="alert" className="text-[12.5px] text-crit">
          {error}
        </p>
      ) : (
        rule && <FieldDescription>{rule}</FieldDescription>
      )}
    </Field>
  )
}
