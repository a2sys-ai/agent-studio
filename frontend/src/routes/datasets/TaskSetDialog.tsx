import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { useDatasetTasks } from '@/api/queries/catalog'
import { useCreateTaskSet, useUpdateTaskSet, type TaskSet } from '@/api/queries/taskSets'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { SearchInput } from '@/components/ui/search-input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { Table, TableBody, TableCell, TableRow } from '@/components/ui/table'
import { Textarea } from '@/components/ui/textarea'
import { focusFirstFieldCaret } from '@/routes/experiments/caretFocus'
import { DialogBody } from '@/routes/experiments/DialogBody'
import { actionFailure, nameRejection, taskSetFailure } from '@/routes/datasets/messages'
import { CategoryTag, DifficultyPill } from '@/routes/datasets/parts'
import { NAME_PATTERN, nameHint } from '@/routes/datasets/taskSetName'

/** Rows drawn at once in the picker table; Select all still takes every search match beyond it. */
const PICKER_ROWS = 100

type Props = {
  datasetTitle: string
  onClose: () => void
} & (
  | {
      mode: 'new'
      dataset: string
      version: string
      /** When opened from the selection bar, a copy of the picked tasks fills Selected. */
      preselected?: string[]
      onCreated: (created: TaskSet) => void
    }
  | { mode: 'edit'; taskSet: TaskSet; onSaved: (saved: TaskSet) => void }
)

/** New taskset and Edit taskset; remounted on every open so values start fresh. */
export function TaskSetDialog(props: Props) {
  const { t } = useTranslation()
  const isNew = props.mode === 'new'
  const set = props.mode === 'edit' ? props.taskSet : null
  const dataset = isNew ? props.dataset : set!.dataset
  const version = isNew ? props.version : (set!.dataset_version ?? '')
  const locked = set !== null && (set.locked || set.run_count > 0)
  const archived = set?.archived ?? false

  const [name, setName] = useState(set?.name ?? '')
  const [description, setDescription] = useState(set?.description ?? '')
  const [published, setPublished] = useState(set ? set.published : true)
  const [names, setNames] = useState<string[]>(
    isNew ? [...(props.preselected ?? [])] : [...set!.task_names],
  )
  const [only, setOnly] = useState(isNew && (props.preselected?.length ?? 0) > 0)
  const [query, setQuery] = useState('')
  const [rejected, setRejected] = useState('')
  const tasks = useDatasetTasks(locked ? '' : dataset, version)
  const create = useCreateTaskSet()
  const update = useUpdateTaskSet(set?.id ?? '')
  const mutation = isNew ? create : update

  const chosen = new Set(names)
  const needle = query.trim().toLowerCase()
  const rows = (tasks.data ?? []).filter(
    (t) => (!only || chosen.has(t.name)) && (!needle || t.name.toLowerCase().includes(needle)),
  )
  const nameOk = NAME_PATTERN.test(name.trim())
  const ready = nameOk && names.length > 0 && !(isNew && tasks.isPending)
  const toggle = (task: string) =>
    setNames((current) =>
      current.includes(task) ? current.filter((n) => n !== task) : [...current, task],
    )

  const failed = (error: Error) => {
    const reason = nameRejection(error)
    if (reason) setRejected(reason)
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || mutation.isPending) return
    if (props.mode === 'new') {
      create.mutate(
        {
          name: name.trim(),
          description,
          dataset,
          dataset_version: version || null,
          task_names: names,
          published,
        },
        { onSuccess: props.onCreated, onError: failed },
      )
      return
    }
    update.mutate(
      {
        ...(locked ? {} : { name: name.trim(), task_names: names }),
        description,
        ...(archived ? {} : { published }),
      },
      { onSuccess: props.onSaved, onError: failed },
    )
  }

  const intro = isNew
    ? t('datasets.taskSetDialog.introNew')
    : locked
      ? set!.run_count > 0
        ? t('datasets.taskSetDialog.introLockedByRuns', { count: set!.run_count })
        : t('datasets.taskSetDialog.introLocked')
      : t('datasets.taskSetDialog.introEditable')
  const loadNote = tasks.isPending
    ? t('datasets.taskSetDialog.loadingTasks')
    : tasks.isError
      ? t('datasets.taskSetDialog.tasksFailed')
      : ''

  return (
    <Dialog open onOpenChange={(next) => !next && props.onClose()}>
      <DialogContent
        className="flex max-h-[calc(100dvh-2rem)] w-[min(40rem,calc(100vw-2rem))] flex-col gap-4 p-5"
        onOpenAutoFocus={focusFirstFieldCaret}
      >
        <DialogHeader>
          <DialogTitle>{isNew ? 'New taskset' : 'Edit taskset'}</DialogTitle>
          <DialogDescription>
            {props.datasetTitle} · {intro}
          </DialogDescription>
        </DialogHeader>
        <DialogBody id="taskset-form" onSubmit={submit}>
          <Field>
            <FieldLabel htmlFor="taskset-name">Name</FieldLabel>
            <Input
              id="taskset-name"
              value={name}
              disabled={locked}
              autoComplete="off"
              aria-invalid={Boolean(rejected) || (name.trim() !== '' && !nameOk) || undefined}
              onChange={(event) => {
                setName(event.target.value)
                setRejected('')
              }}
            />
            {!locked && (
              <FieldDescription className={name.trim() !== '' && !nameOk ? 'text-crit' : undefined}>
                {nameHint()}
              </FieldDescription>
            )}
            {rejected && (
              <FieldDescription role="alert" className="text-crit">
                {rejected}
              </FieldDescription>
            )}
          </Field>
          <Field>
            <FieldLabel htmlFor="taskset-description">Description</FieldLabel>
            <Textarea
              id="taskset-description"
              rows={3}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
            />
          </Field>
          <label className="flex items-center gap-2 text-[13px]">
            <Checkbox
              checked={published}
              disabled={archived}
              onCheckedChange={(next) => setPublished(next === true)}
            />
            {isNew ? 'Publish on create' : 'Published'}
            {archived && (
              <span className="text-muted-foreground">
                {t('datasets.taskSetDialog.archivedNote')}
              </span>
            )}
          </label>

          {locked ? (
            <div>
              <p className="mb-2 text-sm font-medium">Tasks ({names.length})</p>
              <div className="max-h-[200px] overflow-auto rounded-lg border">
                <Table>
                  <TableBody>
                    {names.map((task) => (
                      <TableRow key={task}>
                        <TableCell className="h-auto py-1.5 font-mono text-xs text-muted-foreground">
                          {task}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            </div>
          ) : (
            <div>
              <div className="mb-1.5 flex flex-wrap items-center gap-2">
                <Segmented
                  aria-label="Tasks"
                  size="sm"
                  value={only ? 'selected' : 'all'}
                  onValueChange={(value) => setOnly(value === 'selected')}
                >
                  <SegmentedItem value="all">
                    All tasks · {tasks.data ? tasks.data.length : '–'}
                  </SegmentedItem>
                  <SegmentedItem value="selected">Selected {chosen.size}</SegmentedItem>
                </Segmented>
                <span className="ml-auto flex gap-1.5">
                  <Button
                    type="button"
                    variant="secondary"
                    size="xs"
                    disabled={Boolean(loadNote)}
                    title={t('datasets.taskSetDialog.selectAllTip')}
                    onClick={() => setNames([...new Set([...names, ...rows.map((t) => t.name)])])}
                  >
                    Select all {loadNote ? '' : rows.length}
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    disabled={chosen.size === 0}
                    onClick={() => setNames([])}
                  >
                    Clear selection
                  </Button>
                </span>
              </div>
              <SearchInput
                aria-label="Search tasks"
                placeholder="Search tasks"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                onClear={() => setQuery('')}
                autoComplete="off"
                className="w-[180px]"
              />
              <div className="mt-1.5 max-h-[240px] overflow-auto rounded-lg border">
                <Table>
                  <TableBody>
                    {loadNote ? (
                      <TableRow>
                        <TableCell className="text-muted-foreground">{loadNote}</TableCell>
                      </TableRow>
                    ) : (
                      rows.slice(0, PICKER_ROWS).map((t) => (
                        <TableRow key={t.name}>
                          <TableCell className="w-7">
                            <Checkbox
                              aria-label={t.name}
                              checked={chosen.has(t.name)}
                              onCheckedChange={() => toggle(t.name)}
                            />
                          </TableCell>
                          <TableCell className="font-mono text-xs">{t.name}</TableCell>
                          <TableCell>
                            <DifficultyPill value={t.difficulty} />
                          </TableCell>
                          <TableCell>
                            <CategoryTag value={t.category} />
                          </TableCell>
                        </TableRow>
                      ))
                    )}
                  </TableBody>
                </Table>
              </div>
              {!loadNote && rows.length > PICKER_ROWS && (
                <p className="mt-1 text-xs text-muted-foreground">
                  {t('datasets.taskSetDialog.truncated', {
                    total: rows.length,
                    shown: PICKER_ROWS,
                  })}
                </p>
              )}
            </div>
          )}
          {mutation.error && !nameRejection(mutation.error) && (
            <p role="alert" className="text-xs text-crit">
              {isNew
                ? actionFailure(t('datasets.messages.saveFailed'), mutation.error)
                : taskSetFailure(t('datasets.messages.saveFailed'), mutation.error)}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" variant="secondary" onClick={props.onClose}>
            Cancel
          </Button>
          <Button type="submit" form="taskset-form" disabled={!ready || mutation.isPending}>
            {isNew ? (published ? 'Create & Publish' : 'Create hidden') : 'Save'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
