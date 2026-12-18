import type { ReactNode } from 'react'

import { BackButton } from '@/components/BackButton'
import { useTopbarCrumbs, type Crumb } from '@/layouts/crumbs'

/**
 * Header of the Experiments screens; parent locations go to the top bar crumbs.
 * `below` is the line under the title (owner, counts, status); `description` goes below that.
 */
export function ExperimentsHeader({
  title,
  back,
  status,
  below,
  description,
  actions,
}: {
  title: ReactNode
  back?: Crumb | Crumb[]
  /** Right side of the title row (labels, status). */
  status?: ReactNode
  below?: ReactNode
  description?: ReactNode
  actions?: ReactNode
}) {
  useTopbarCrumbs(back === undefined ? [] : [back].flat())
  return (
    <div className="mb-4">
      <div data-slot="page-header" className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex min-w-0 items-center gap-1.5">
              <BackButton back={back} />
              <h1 className="font-heading text-[24px] font-semibold">{title}</h1>
            </div>
            {status}
          </div>
          {below}
          {description && (
            <p className="mt-1 max-w-3xl text-[13px] text-muted-foreground">{description}</p>
          )}
        </div>
        {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
      </div>
    </div>
  )
}
