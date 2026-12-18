import { useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { Link, useNavigate } from 'react-router'

import { api, ApiError } from '@/api/client'
import { AUTH_METHODS_KEY, ME_KEY } from '@/api/queries/auth'
import { LOGIN_PATH } from '@/app/screens'
import { fieldErrors } from '@/auth/password/queries'
import { Button } from '@/components/ui/button'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'

type FieldName = 'name' | 'email' | 'password'
type Values = Record<FieldName, string>

const MIN_PASSWORD_LENGTH = 12
const MAX_PASSWORD_LENGTH = 128

/** The server's field message is English; each field has one localized message instead. */
const FIELD_MESSAGE: Record<FieldName, string> = {
  name: 'common.signUpForm.nameInvalid',
  email: 'common.signUpForm.emailInvalid',
  password: 'common.signUpForm.passwordRule',
}

/** Names the password rule that was broken, checked the way the server checks it. */
function passwordMessage({ password, email }: Values): string {
  // The server counts code points, so an emoji is one character, not two.
  const length = [...password].length
  if (length < MIN_PASSWORD_LENGTH) return 'common.signUpForm.passwordTooShort'
  if (length > MAX_PASSWORD_LENGTH) return 'common.signUpForm.passwordTooLong'
  if (password.trim().toLowerCase() === email.trim().toLowerCase()) {
    return 'common.signUpForm.passwordIsEmail'
  }
  return FIELD_MESSAGE.password
}

/** The domain the server named when it refused an email outside `ALLOWED_EMAIL_DOMAIN`. */
function allowedDomain(error: unknown): string | undefined {
  if (!(error instanceof ApiError) || error.status !== 422 || !Array.isArray(error.detail)) return
  for (const item of error.detail as { type?: string; ctx?: { domain?: unknown } }[]) {
    if (item.type === 'email_domain' && typeof item.ctx?.domain === 'string') return item.ctx.domain
  }
}

function failure(
  error: unknown,
  values: Values,
): { form?: string; fields: Partial<Record<FieldName, string>>; domain?: string } {
  const fields: Partial<Record<FieldName, string>> = {}
  for (const field of Object.keys(fieldErrors(error))) {
    if (field === 'password') fields.password = passwordMessage(values)
    else if (field in FIELD_MESSAGE) fields[field as FieldName] = FIELD_MESSAGE[field as FieldName]
  }
  const domain = allowedDomain(error)
  if (domain) return { fields: { ...fields, email: 'common.signUpForm.emailDomain' }, domain }
  if (Object.keys(fields).length > 0) return { fields }
  if (error instanceof ApiError && error.status === 409) {
    return { form: 'common.signUpForm.refused', fields }
  }
  return { form: 'common.signUpForm.serverError', fields }
}

export function PasswordSignUp() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [values, setValues] = useState<Values>({
    name: '',
    email: '',
    password: '',
  })
  const [error, setError] = useState<ReturnType<typeof failure>>({ fields: {} })
  const [pending, setPending] = useState(false)

  function set(field: FieldName) {
    return (event: { target: { value: string } }) => {
      setValues((current) => ({ ...current, [field]: event.target.value }))
      // Editing a field clears its message; the email also clears "same as the email".
      setError((current) => {
        const fields = { ...current.fields }
        delete fields[field]
        if (field === 'email' && fields.password === 'common.signUpForm.passwordIsEmail') {
          delete fields.password
        }
        return { ...current, fields }
      })
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    setPending(true)
    setError({ fields: {} })
    try {
      const { data } = await api.POST('/api/auth/password/signup', { body: values })
      queryClient.setQueryData(ME_KEY, data ?? null)
      navigate('/', { replace: true })
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 404) {
        // Sign-up may have been turned off after the options loaded. Asking again makes the
        // sign-up screen say so and drops the Sign up link; any other 404 stays a server error.
        void queryClient.refetchQueries({ queryKey: AUTH_METHODS_KEY }, { cancelRefetch: false })
      }
      setError(failure(caught, values))
      setPending(false)
    }
  }

  function fieldError(field: FieldName) {
    const key = error.fields[field]
    return key ? (
      <p role="alert" className="text-[12.5px] break-keep text-crit">
        {t(key, { domain: error.domain })}
      </p>
    ) : null
  }

  return (
    <form className="space-y-4" onSubmit={submit}>
      {error.form && (
        <p
          role="alert"
          className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2.5 text-sm break-keep text-destructive"
        >
          <Trans
            i18nKey={error.form}
            components={{ signIn: <Link to={LOGIN_PATH} className="font-medium underline" /> }}
          />
        </p>
      )}
      <fieldset disabled={pending} className="space-y-4">
        <Field>
          <FieldLabel htmlFor="password-signup-name">{t('common.signUpForm.name')}</FieldLabel>
          <Input
            id="password-signup-name"
            autoComplete="name"
            required
            className="h-11"
            aria-invalid={!!error.fields.name || undefined}
            value={values.name}
            onChange={set('name')}
          />
          {fieldError('name')}
        </Field>
        <Field>
          <FieldLabel htmlFor="password-signup-email">{t('common.signUpForm.email')}</FieldLabel>
          <Input
            id="password-signup-email"
            type="email"
            autoComplete="username"
            required
            className="h-11"
            aria-invalid={!!error.fields.email || undefined}
            value={values.email}
            onChange={set('email')}
          />
          {fieldError('email')}
        </Field>
        <Field>
          <FieldLabel htmlFor="password-signup-password">
            {t('common.signUpForm.password')}
          </FieldLabel>
          <Input
            id="password-signup-password"
            type="password"
            autoComplete="new-password"
            required
            className="h-11"
            aria-invalid={!!error.fields.password || undefined}
            value={values.password}
            onChange={set('password')}
          />
          {fieldError('password') ?? (
            <FieldDescription className="break-keep">
              {t('common.signUpForm.passwordRule')}
            </FieldDescription>
          )}
        </Field>
      </fieldset>
      <Button type="submit" className="h-11 w-full" disabled={pending}>
        {t(pending ? 'common.signUpForm.submitting' : 'common.signUpForm.submit')}
      </Button>
    </form>
  )
}
