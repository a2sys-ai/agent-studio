import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import type { Dataset, TaskStats } from '@/api/queries/catalog'
import type { TaskSetSummary } from '@/api/queries/taskSets'
import { ArchivedChip } from '@/components/ArchivedChip'
import { Tooltip } from '@/components/Tooltip'
import { Alert, AlertAction, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { TableCell, TableHead } from '@/components/ui/table'
import { Tag } from '@/components/ui/tag'
import { cn } from '@/lib/utils'
import { Meter } from '@/routes/experiments/ExperimentBars'
import { pct } from '@/routes/experiments/stats'
import {
  SOURCE_LABEL,
  rateOf,
  rateTone,
  shortVersion,
  solveCellOf,
  type Difficulty,
} from '@/routes/datasets/format'

const SOURCE_COLOR = { registry: 'gray', hub: 'gray', inhouse: 'teal' } as const

export function SourceBadge({ source }: { source: Dataset['source'] }) {
  return (
    <Tag
      color={SOURCE_COLOR[source]}
      className="h-auto shrink-0 px-[5px] font-sans text-[10.5px] leading-4 font-semibold"
    >
      {SOURCE_LABEL[source]}
    </Tag>
  )
}

export function VersionMeta({ version }: { version: string }) {
  return (
    <span className="font-mono text-xs text-muted-foreground" title={version}>
      {shortVersion(version)}
    </span>
  )
}

/** Dataset publish state, shown only to admins. */
export function PublishedBadge({ published }: { published: boolean }) {
  return <StateDot on={published}>{published ? 'Published' : 'Unpublished'}</StateDot>
}

/** Publish state: green dot and text when on, light gray when off. */
function StateDot({ on, children }: { on: boolean; children: ReactNode }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 text-[11.5px] font-semibold whitespace-nowrap',
        on ? 'text-good' : 'text-subtle',
      )}
    >
      <i aria-hidden className="size-[7px] rounded-full bg-current" />
      {children}
    </span>
  )
}

/** The three taskset states: Published, Hidden, Archived. */
export function TaskSetStateChip({ set }: { set: Pick<TaskSetSummary, 'archived' | 'published'> }) {
  if (set.archived) return <ArchivedChip />
  return <StateDot on={set.published}>{set.published ? 'Published' : 'Hidden'}</StateDot>
}

/** Publish switch inside a table; stops the click from reaching the row. */
export function PublishSwitch({
  on,
  label,
  title,
  disabled,
  onChange,
}: {
  on: boolean
  label: string
  title: string
  disabled?: boolean
  onChange: (next: boolean) => void
}) {
  return (
    <label
      className="inline-flex items-center gap-1.5 text-xs whitespace-nowrap"
      title={title}
      onClick={(event) => event.stopPropagation()}
    >
      <Switch checked={on} disabled={disabled} onCheckedChange={onChange} aria-label={title} />
      <span className={on ? 'text-foreground' : 'text-muted-foreground'}>{label}</span>
    </label>
  )
}

const DIFF_CLASS: Record<Difficulty, string> = {
  easy: 'bg-good-weak text-good',
  medium: 'bg-warn-weak text-warn',
  hard: 'bg-crit-weak text-crit',
}

export function DifficultyPill({ value }: { value: string | null }) {
  if (!value) return <span className="text-muted-foreground">–</span>
  return (
    <span
      className={cn(
        'inline-block rounded-[4px] px-1.5 text-[11px] font-semibold',
        DIFF_CLASS[value as Difficulty] ?? 'bg-panel-3',
      )}
    >
      {value}
    </span>
  )
}

export function CategoryTag({ value, count }: { value: string | null; count?: number }) {
  if (!value) return <span className="text-muted-foreground">–</span>
  return (
    <Tag>
      {value}
      {count !== undefined && <b className="font-semibold text-foreground">{count}</b>}
    </Tag>
  )
}

/** Bar of easy, medium and hard shares; `–` when all are 0. */
export function DifficultyBar({
  counts,
  total,
  width,
}: {
  counts: Record<Difficulty, number>
  total: number
  width?: number
}) {
  const sum = counts.easy + counts.medium + counts.hard
  if (!sum) return <span className="text-muted-foreground">–</span>
  const part = (n: number) => `${(n / Math.max(total, 1)) * 100}%`
  return (
    <div
      className="flex h-2 overflow-hidden rounded-full bg-panel-3"
      style={width ? { width } : undefined}
      title={`easy ${counts.easy} · medium ${counts.medium} · hard ${counts.hard}`}
    >
      <i className="block h-full bg-good" style={{ width: part(counts.easy) }} />
      <i className="block h-full bg-warn" style={{ width: part(counts.medium) }} />
      <i className="block h-full bg-crit" style={{ width: part(counts.hard) }} />
    </div>
  )
}

const TONE_FILL = { good: 'bg-good', warn: 'bg-warn', crit: 'bg-crit' } as const

/** Resolved / scored, colored in three bands: 70% and up, 30% and below, in between. */
export function ResolvedValue({
  stat,
  unfetched = '',
  width = 90,
}: {
  stat: TaskStats | undefined
  /** Text shown while the stats are missing, instead of saying there is no record. */
  unfetched?: string
  width?: number
}) {
  const { t } = useTranslation()
  const rate = rateOf(stat)
  if (rate === null || !stat)
    return (
      <span className="text-xs text-muted-foreground">
        {unfetched || t('datasets.parts.noRecord')}
      </span>
    )
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      <Meter value={rate} fill={TONE_FILL[rateTone(rate)]} width={width} />
      <span className="font-mono text-xs tabular-nums">{pct(rate)}</span>
      <span className="text-xs text-muted-foreground">
        {stat.solved} / {stat.attempts}
      </span>
    </span>
  )
}

export function StatHead({ children }: { children: ReactNode }) {
  return (
    <TableHead className="text-right">
      {children}
      <span className="block text-[10.5px] font-normal text-subtle">avg · min – max</span>
    </TableHead>
  )
}

/** Solve cost and Solve time cell: average in bold on top, min – max below. */
export function StatCell({
  stat,
  kind,
  unfetched = '',
}: {
  stat: TaskStats | undefined
  kind: 'cost' | 'time'
  /** Text for the cell description while the stats are missing. */
  unfetched?: string
}) {
  const text = solveCellOf(stat, kind)
  if ('empty' in text)
    return (
      <TableCell className="text-right" title={unfetched || text.empty}>
        <span className="text-muted-foreground">–</span>
      </TableCell>
    )
  return (
    <TableCell className="text-right font-mono leading-tight whitespace-nowrap tabular-nums">
      <span className="block font-semibold text-foreground">{text.avg}</span>
      <span className="mt-0.5 block text-[11.5px] text-muted-foreground">{text.range}</span>
    </TableCell>
  )
}

/** Several small metric cells, each with name, value and description. */
export function Facts({ children }: { children: ReactNode }) {
  return (
    <div className="mb-3.5 grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-2.5">
      {children}
    </div>
  )
}

export function Fact({
  label,
  value,
  sub,
  title,
}: {
  label: string
  value: ReactNode
  sub?: ReactNode
  title?: string
}) {
  return (
    <div className="min-w-0 rounded-lg border bg-card px-3 py-2.5" title={title}>
      <p className="text-[11px] text-muted-foreground">{label}</p>
      <div className="mt-0.5 font-mono text-base font-semibold tabular-nums">{value}</div>
      {sub && <p className="mt-0.5 text-[11px] text-subtle">{sub}</p>}
    </div>
  )
}

/** Inline bar that reports a result in place. */
export function Flash({ message, onDismiss }: { message: string; onDismiss: () => void }) {
  if (!message) return null
  return (
    <Alert className="mb-3">
      <AlertDescription className="text-foreground">{message}</AlertDescription>
      <AlertAction>
        <Button variant="secondary" size="xs" onClick={onDismiss}>
          Dismiss
        </Button>
      </AlertAction>
    </Alert>
  )
}

/** Disabled button with a tooltip; disabled buttons ignore the pointer, so the wrapper takes it. */
export function WithReason({ reason, children }: { reason: string; children: ReactNode }) {
  if (!reason) return <>{children}</>
  return (
    <Tooltip label={reason}>
      <span tabIndex={0} className="inline-flex">
        {children}
      </span>
    </Tooltip>
  )
}

/** Experiment chips that link to each Experiment. */
export function ExperimentChips({ experiments }: { experiments: { id: string; name: string }[] }) {
  if (!experiments.length) return <span className="text-muted-foreground">–</span>
  return (
    <span className="inline-flex flex-wrap gap-1">
      {experiments.map((e) => (
        <Link key={e.id} to={`/experiments/${e.id}`} onClick={(event) => event.stopPropagation()}>
          <Tag className="hover:text-foreground">{e.name}</Tag>
        </Link>
      ))}
    </span>
  )
}
