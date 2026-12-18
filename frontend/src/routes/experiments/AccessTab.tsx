import { useTranslation } from 'react-i18next'

import {
  useSetExperimentEditors,
  useUpdateExperiment,
  type Experiment,
} from '@/api/queries/experiments'
import { AccessCard, type AccessHints } from '@/components/access/AccessCard'
import { can } from '@/lib/access'

export function AccessTab({ experiment }: { experiment: Experiment }) {
  const { t } = useTranslation()
  const hints: AccessHints = {
    noun: 'experiment',
    private: t('experiments.accessTab.private'),
    public: t('experiments.accessTab.public'),
    editors: t('experiments.accessTab.editors'),
  }
  const visibility = useUpdateExperiment(experiment.id)
  const editors = useSetExperimentEditors(experiment.id)
  return (
    <AccessCard
      subject={experiment}
      manage={can(experiment, 'manage_access')}
      hints={hints}
      visibility={{
        pending: visibility.isPending,
        error: visibility.error?.message,
        reset: visibility.reset,
      }}
      editors={{
        pending: editors.isPending,
        error: editors.error?.message,
        reset: editors.reset,
      }}
      onVisibility={(next) => visibility.mutate({ visibility: next })}
      onEditors={(emails) => editors.mutate(emails)}
    />
  )
}
