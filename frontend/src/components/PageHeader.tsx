import type { ReactNode } from 'react'

import { BackButton } from '@/components/BackButton'
import { useTopbarCrumbs, type Crumb } from '@/layouts/crumbs'

type PageHeaderProps = {
  title: ReactNode
  description?: string
  /** Where the screen sits, shown above the title */
  eyebrow?: string
  /** Where a subview goes back to; with several crumbs, top first */
  back?: Crumb | Crumb[]
  /** Action slot on the right, such as refresh, filters and create buttons */
  actions?: ReactNode
  /** Shown right next to the title, such as a label chip or status badge */
  titleAside?: ReactNode
  /** Line below the title, for content that would push the header aside, such as a growing list */
  belowTitle?: ReactNode
}

export function PageHeader({
  title,
  description,
  eyebrow,
  back,
  actions,
  titleAside,
  belowTitle,
}: PageHeaderProps) {
  useTopbarCrumbs(back === undefined ? [] : [back].flat())
  return (
    <header className="mb-4.5 flex flex-wrap items-end justify-between gap-4">
      <div>
        {eyebrow && (
          <p className="mb-1.5 text-[11px] font-semibold tracking-[0.1em] text-primary uppercase">
            {eyebrow}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex min-w-0 items-center gap-1.5">
            <BackButton back={back} />
            <h1 className="text-[24px] font-semibold">{title}</h1>
          </div>
          {titleAside}
        </div>
        {belowTitle && <div className="mt-2">{belowTitle}</div>}
        {description && (
          <p className="mt-1 max-w-3xl text-[13px] text-muted-foreground">{description}</p>
        )}
      </div>
      {actions && (
        // When narrow, wrap whole buttons to the next line without breaking their text.
        <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2 *:whitespace-nowrap">
          {actions}
        </div>
      )}
    </header>
  )
}
