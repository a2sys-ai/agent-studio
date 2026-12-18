import { useTranslation } from 'react-i18next'

import type { DatasetTask, TaskStats } from '@/api/queries/catalog'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { SearchInput } from '@/components/ui/search-input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { cn } from '@/lib/utils'
import { categoryCounts, hasMetadata, networkOf, type TaskSort } from '@/routes/datasets/format'
import {
  CategoryTag,
  DifficultyPill,
  ResolvedValue,
  StatCell,
  StatHead,
} from '@/routes/datasets/parts'
import { FIRST_ROWS, type TaskView } from '@/routes/datasets/taskView'

const SORTS: [TaskSort, string][] = [
  ['name', 'Name'],
  ['resolved', 'Lowest resolved'],
  ['cost', 'Highest solve cost'],
  ['time', 'Longest solve time'],
]

export function TasksTab({
  tasks,
  total,
  loading,
  failed,
  stats,
  statsNote,
  view,
  admin,
  picked,
  openTask,
  compact,
  onTogglePick,
  onPickAll,
  onOpen,
}: {
  tasks: DatasetTask[]
  total: number
  loading: boolean
  failed: boolean
  stats: Map<string, TaskStats>
  /** Why the stats are missing, or an empty string once they arrived. */
  statsNote: string
  view: TaskView
  admin: boolean
  picked: Set<string>
  openTask: string | null
  /** With a task detail open, Category, Network, Solve cost and Solve time collapse. */
  compact: boolean
  onTogglePick: (name: string) => void
  onPickAll: (names: string[]) => void
  onOpen: (name: string) => void
}) {
  const { t: translate } = useTranslation()
  const meta = hasMetadata(tasks)
  const columns = (admin ? 1 : 0) + (compact ? 3 : 7)
  const note = loading
    ? translate('datasets.tasks.loading')
    : failed
      ? translate('datasets.tasks.failed')
      : view.filtered.length === 0
        ? translate('datasets.tasks.noMatch')
        : ''
  return (
    <>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        {meta && (
          <>
            <Segmented
              aria-label="Difficulty"
              size="sm"
              value={view.difficulty}
              onValueChange={view.setDifficulty}
            >
              <SegmentedItem value="all">All</SegmentedItem>
              <SegmentedItem value="easy">easy</SegmentedItem>
              <SegmentedItem value="medium">medium</SegmentedItem>
              <SegmentedItem value="hard">hard</SegmentedItem>
            </Segmented>
            <Select value={view.category} onValueChange={view.setCategory}>
              <SelectTrigger aria-label="Category" size="sm" className="w-[180px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All categories</SelectItem>
                {categoryCounts(tasks).map(([name]) => (
                  <SelectItem key={name} value={name}>
                    {name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </>
        )}
        <SearchInput
          aria-label="Search tasks"
          placeholder="Search tasks"
          value={view.query}
          onChange={(event) => view.setQuery(event.target.value)}
          onClear={() => view.setQuery('')}
          autoComplete="off"
          className="w-[200px]"
        />
        <Select value={view.sort} onValueChange={(value) => view.setSort(value as TaskSort)}>
          <SelectTrigger aria-label="Sort" size="sm" className="w-[180px]">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {SORTS.map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <span className="ml-auto text-xs text-muted-foreground">
          {loading || failed ? '–' : view.filtered.length} / {total}
        </span>
        {admin && (
          <Button
            variant="secondary"
            size="xs"
            title={translate('datasets.tasks.selectAllTip')}
            disabled={loading || failed}
            onClick={() => onPickAll(view.filtered.map((t) => t.name))}
          >
            Select all {loading || failed ? '' : view.filtered.length}
          </Button>
        )}
      </div>

      <Table data-tasks-table>
        <TableHeader>
          <TableRow>
            {admin && <TableHead className="w-7" />}
            <TableHead>Task</TableHead>
            <TableHead>Difficulty</TableHead>
            {!compact && <TableHead>Category</TableHead>}
            {!compact && <TableHead>Network</TableHead>}
            <TableHead>Resolved</TableHead>
            {!compact && <StatHead>Solve cost</StatHead>}
            {!compact && <StatHead>Solve time</StatHead>}
          </TableRow>
        </TableHeader>
        <TableBody>
          {note ? (
            <TableRow>
              <TableCell colSpan={columns} className="text-muted-foreground">
                {note}
              </TableCell>
            </TableRow>
          ) : (
            view.visible.map((t) => {
              const stat = stats.get(t.name)
              const on = picked.has(t.name)
              return (
                <TableRow
                  key={t.name}
                  data-task-row={t.name}
                  data-state={on ? 'selected' : undefined}
                  className={cn('cursor-pointer', openTask === t.name && 'bg-primary-weak')}
                  onClick={() => onOpen(t.name)}
                >
                  {admin && (
                    <TableCell onClick={(event) => event.stopPropagation()}>
                      <Checkbox
                        checked={on}
                        aria-label={translate('datasets.tasks.selectTask', { name: t.name })}
                        onCheckedChange={() => onTogglePick(t.name)}
                      />
                    </TableCell>
                  )}
                  <TableCell className="font-mono text-xs whitespace-normal text-foreground">
                    {t.name}
                  </TableCell>
                  <TableCell>
                    <DifficultyPill value={t.difficulty} />
                  </TableCell>
                  {!compact && (
                    <TableCell>
                      <CategoryTag value={t.category} />
                    </TableCell>
                  )}
                  {!compact && (
                    <TableCell className="text-xs whitespace-nowrap text-muted-foreground">
                      {networkOf(t.network_mode) ?? '–'}
                    </TableCell>
                  )}
                  <TableCell>
                    <ResolvedValue stat={stat} unfetched={statsNote} />
                  </TableCell>
                  {!compact && <StatCell stat={stat} kind="cost" unfetched={statsNote} />}
                  {!compact && <StatCell stat={stat} kind="time" unfetched={statsNote} />}
                </TableRow>
              )
            })
          )}
        </TableBody>
      </Table>
      {!note && view.filtered.length > FIRST_ROWS && (
        <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border bg-muted px-3 py-2 text-[12.5px]">
          {view.showAll ? (
            <>
              <span>
                Showing all <b>{view.filtered.length}</b>
              </span>
              <Button
                variant="link"
                size="xs"
                className="ml-auto"
                onClick={() => view.setShowAll(false)}
              >
                Show first {FIRST_ROWS}
              </Button>
            </>
          ) : (
            <>
              <span>
                Showing first <b>{FIRST_ROWS}</b> of {view.filtered.length}
              </span>
              <Button
                variant="link"
                size="xs"
                className="ml-auto"
                onClick={() => view.setShowAll(true)}
              >
                Show all {view.filtered.length}
              </Button>
            </>
          )}
        </div>
      )}
      <p className="mt-2 text-xs text-muted-foreground">
        {translate('datasets.tasks.footnote')}
        {admin && translate('datasets.tasks.footnoteAdmin')}
      </p>
    </>
  )
}
