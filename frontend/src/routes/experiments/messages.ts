import i18n from '@/i18n'

// Live bindings that follow the language, so the dialogs reading them need no change.
export let DUPLICATE_NAME = ''
export let UNFINISHED_RUNS = ''

function translate() {
  DUPLICATE_NAME = i18n.t('experiments.messages.duplicateName')
  UNFINISHED_RUNS = i18n.t('experiments.messages.unfinishedRuns')
}

translate()
i18n.on('languageChanged', translate)
