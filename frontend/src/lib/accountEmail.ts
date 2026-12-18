import i18n from '@/i18n'

/**
 * Email of the account that issued the credential; same rule as backend ACCOUNT_EMAIL_PATTERN.
 * The runner appends it to `OTEL_RESOURCE_ATTRIBUTES` as `enduser.id=<value>`, so `,` `=` fail.
 */
export const ACCOUNT_EMAIL_PATTERN = /^[^@\s,=]+@[^@\s,=]+$/

// A live binding that follows the language, so the dialog reading it needs no change.
export let ACCOUNT_EMAIL_TIP = ''

function translate() {
  ACCOUNT_EMAIL_TIP = i18n.t('common.accountEmail.tip')
}

translate()
i18n.on('languageChanged', translate)

export const ACCOUNT_EMAIL_ERROR = 'Enter an email address without commas, equals signs or spaces.'
