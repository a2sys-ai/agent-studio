import { useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'

import { api, ApiError } from '@/api/client'
import { ME_KEY } from '@/api/queries/auth'
import { Button } from '@/components/ui/button'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'

/** The language file key, not the text, so switching the language also changes a shown error. */
function messageKeyFor(error: unknown): string {
  // 422: a password longer than the server accepts cannot be anyone's password.
  if (error instanceof ApiError && (error.status === 401 || error.status === 422)) {
    return 'common.apiError.signInRefused'
  }
  if (error instanceof ApiError && error.status === 429) return 'common.login.locked'
  return 'common.login.serverError'
}

export function PasswordLogin() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    setPending(true)
    setError(null)
    try {
      const { data } = await api.POST('/api/auth/password/login', { body: { email, password } })
      queryClient.setQueryData(ME_KEY, data ?? null)
      navigate('/', { replace: true })
    } catch (caught) {
      setError(messageKeyFor(caught))
      setPending(false)
    }
  }

  return (
    <form className="space-y-4" onSubmit={submit}>
      {error && (
        <p
          role="alert"
          className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2.5 text-sm text-destructive"
        >
          {t(error)}
        </p>
      )}
      <Field>
        <FieldLabel htmlFor="password-login-email">Email</FieldLabel>
        <Input
          id="password-login-email"
          type="email"
          autoComplete="username"
          required
          className="h-11"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
      </Field>
      <Field>
        <FieldLabel htmlFor="password-login-password">Password</FieldLabel>
        <Input
          id="password-login-password"
          type="password"
          autoComplete="current-password"
          required
          className="h-11"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
      </Field>
      <Button type="submit" className="h-11 w-full" disabled={pending}>
        Sign in
      </Button>
    </form>
  )
}
