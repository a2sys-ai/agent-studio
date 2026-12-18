import i18n from '@/i18n'

/**
 * Same set as NAME_PATTERN in models/task_set.py; checked
 * here first since the server would reject it anyway.
 */
export const NAME_PATTERN = /^[A-Za-z0-9_.-]+$/

export const nameHint = () => i18n.t('datasets.taskSetDialog.nameHint')
