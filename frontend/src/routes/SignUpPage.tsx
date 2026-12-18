import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import { useSignUpMethods } from '@/api/queries/auth'
import { LOGIN_PATH } from '@/app/screens'
import { enabledIn, signupExtensions } from '@/auth/extensions'
import { LanguageMenu } from '@/components/LanguageMenu'
import { AppLogo } from '@/components/ui/app-header'
import { Button } from '@/components/ui/button'

/** Same frame as the sign-in screen, with the forms of the methods that take sign-ups. */
export function SignUpPage() {
  const { t } = useTranslation()
  const signUpMethods = useSignUpMethods()
  const forms = enabledIn(signupExtensions, signUpMethods.data)
  // Offline, the request waits without failing; say so instead of drawing an empty column.
  const offline = signUpMethods.isPending && signUpMethods.fetchStatus === 'paused'
  // Nothing is drawn until the options arrive, so the column does not jump or switch title.
  const loading = signUpMethods.isPending && !offline
  const closed = signUpMethods.isSuccess && forms.length === 0

  return (
    <main className="grid min-h-screen bg-card lg:grid-cols-2">
      <section className="flex flex-col p-8" aria-busy={loading || undefined}>
        {!loading && (
          <div className="mx-auto flex w-full max-w-xs flex-1 flex-col justify-center gap-10">
            <div className="flex flex-col items-center gap-5 text-center">
              <AppLogo className="size-12 rounded-[13px] after:inset-[12px] after:rounded-[4px]" />
              <h1 className="text-2xl font-semibold tracking-[-0.02em]">
                {t(closed ? 'common.signUp.closedTitle' : 'common.signUp.title')}
              </h1>
            </div>

            {(signUpMethods.isError || offline) && (
              <div
                role="alert"
                className="flex items-center justify-between gap-3 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2.5 text-sm break-keep text-destructive"
              >
                {t('common.signUp.loadFailed')}
                <Button
                  variant="outline"
                  size="sm"
                  disabled={signUpMethods.isFetching}
                  onClick={() => void signUpMethods.refetch()}
                >
                  {t('common.signUp.retry')}
                </Button>
              </div>
            )}

            {closed && (
              <p className="rounded-md border px-3 py-2.5 text-sm break-keep text-muted-foreground">
                {t('common.signUp.closed')}
              </p>
            )}

            {forms.length > 0 && (
              <div className="space-y-3">
                {forms.map(({ method, Component }) => (
                  <Component key={method} />
                ))}
              </div>
            )}

            <p className="text-center text-sm text-muted-foreground">
              {t('common.signUp.haveAccount')}{' '}
              <Link to={LOGIN_PATH} className="font-medium text-primary hover:underline">
                {t('common.signUp.signIn')}
              </Link>
            </p>
          </div>
        )}

        {/* Same place as on the sign-in screen, shown while the form loads too. */}
        <div className="mt-auto flex justify-center pt-8">
          <LanguageMenu />
        </div>
      </section>

      <div
        aria-hidden="true"
        className="relative hidden overflow-hidden bg-[linear-gradient(135deg,var(--primary),var(--chart-4))] lg:block"
      >
        <div className="absolute -top-24 -right-24 size-[28rem] rounded-[5rem] border-2 border-white/15" />
        <div className="absolute top-16 right-16 size-64 rounded-[3rem] border-2 border-white/20" />
      </div>
    </main>
  )
}
