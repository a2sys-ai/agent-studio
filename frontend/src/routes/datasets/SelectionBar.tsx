import { Trans, useTranslation } from 'react-i18next'

import { Button } from '@/components/ui/button'
import { pickGroups, type Pick } from '@/routes/datasets/selection'

/** Bar shown below when an admin picks tasks. A taskset is made within a single dataset. */
export function SelectionBar({
  picks,
  onClear,
  onCreate,
}: {
  picks: Map<string, Pick>
  onClear: () => void
  onCreate: (group: Pick[]) => void
}) {
  const { t } = useTranslation()
  if (!picks.size) return null
  const groups = pickGroups(picks)
  return (
    <div
      role="region"
      aria-label={t('datasets.selectionBar.label')}
      className="sticky bottom-0 z-10 -mx-7 mt-3.5 -mb-5.5 flex flex-wrap items-center gap-2.5 bg-foreground px-7 py-2.5 text-[13px] text-background max-md:-mx-4 max-md:px-4"
    >
      <span>
        <Trans
          i18nKey="datasets.selectionBar.summary"
          values={{ tasks: picks.size, datasets: groups.length }}
          components={{ b: <b className="font-mono" /> }}
        />
      </span>
      <span className="ml-auto flex items-center gap-1.5">
        <Button variant="secondary" size="sm" onClick={onClear}>
          Clear selection
        </Button>
        <span title={groups.length === 1 ? undefined : t('datasets.selectionBar.oneDatasetOnly')}>
          <Button
            variant="secondary"
            size="sm"
            disabled={groups.length !== 1}
            onClick={() => onCreate(groups[0])}
          >
            Create taskset
          </Button>
        </span>
      </span>
    </div>
  )
}
