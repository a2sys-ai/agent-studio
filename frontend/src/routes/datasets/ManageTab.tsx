import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import {
  usePinDatasetVersion,
  useRefreshDatasets,
  useSetDatasetPublished,
  useUpdateDatasetProfile,
  type Dataset,
  type DatasetTask,
} from '@/api/queries/catalog'
import type { TaskSetSummary } from '@/api/queries/taskSets'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'
import { Button } from '@/components/ui/button'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { StatusPill } from '@/components/ui/status-pill'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import i18n from '@/i18n'
import { useUserLabel } from '@/lib/userLabel'
import {
  SOURCE_LABEL,
  datasetNetworkText,
  monthDay,
  shortVersion,
  titleOf,
} from '@/routes/datasets/format'
import { actionFailure, pinFailure, publishFailure } from '@/routes/datasets/messages'

/** Who published and when; the field is left out for publications without a record. */
function publishedText(d: Dataset, userLabel: ReturnType<typeof useUserLabel>) {
  const by = d.published_by ? userLabel(d.published_by, { short: true }) : ''
  const at = d.published_at ? monthDay(d.published_at) : ''
  if (by && at) return i18n.t('datasets.manage.publishedByAt', { by, at })
  if (by) return i18n.t('datasets.manage.publishedBy', { by })
  if (at) return i18n.t('datasets.manage.publishedAt', { at })
  return ''
}

function latestText(d: Dataset) {
  if (d.source === 'registry') return i18n.t('datasets.manage.latestRegistry')
  if (d.version !== d.latest_version) return d.latest_version
  return d.source === 'hub'
    ? i18n.t('datasets.manage.latestHub')
    : i18n.t('datasets.manage.latestGit')
}

export function ManageTab({
  dataset: d,
  tasks,
  sets,
  experiments,
  runs,
  onFlash,
  onVersion,
}: {
  dataset: Dataset
  tasks: DatasetTask[] | undefined
  /** undefined means it was not received. */
  sets: TaskSetSummary[] | undefined
  experiments: number | undefined
  runs: number | undefined
  onFlash: (message: string) => void
  /** Changing the version moves to that version's screen. */
  onVersion: (version: string) => void
}) {
  const { t } = useTranslation()
  const publish = useSetDatasetPublished()
  const userLabel = useUserLabel()
  const profile = useUpdateDatasetProfile(d.name)
  const refresh = useRefreshDatasets()
  const [title, setTitle] = useState(d.title)
  const [description, setDescription] = useState(d.description)
  const [use, setUse] = useState(d.recommended_use)
  const [picking, setPicking] = useState(false)

  const togglePublish = (next: boolean) =>
    publish.mutate(
      { name: d.name, version: d.version, published: next },
      {
        onSuccess: () =>
          onFlash(
            next
              ? t('datasets.messages.datasetPublished', { name: titleOf(d) })
              : t('datasets.messages.datasetUnpublished', { name: titleOf(d) }),
          ),
        onError: (error) => onFlash(publishFailure(error)),
      },
    )
  const save = () =>
    profile.mutate(
      { title: title.trim(), description: description.trim(), recommended_use: use.trim() },
      {
        onSuccess: () =>
          onFlash(t('datasets.manage.descriptionSaved', { name: title.trim() || d.name })),
        onError: (error) =>
          onFlash(actionFailure(t('datasets.messages.saveDescriptionFailed'), error)),
      },
    )
  const reread = () =>
    refresh.mutate(undefined, {
      onSuccess: () => onFlash(t('datasets.manage.registryRefreshed')),
      onError: (error) =>
        onFlash(actionFailure(t('datasets.messages.refreshRegistryFailed'), error)),
    })
  const hidden = sets?.filter((s) => !s.published && !s.archived).length
  const archived = sets?.filter((s) => s.archived).length ?? 0

  return (
    <>
      <section className="mb-3.5 rounded-lg border border-warn bg-card px-3.5 py-3">
        <h3 className="mb-1.5 flex items-center gap-2 text-[13px] font-semibold">
          Publish{' '}
          <StatusPill tone="warn" className="h-5 border border-warn px-2 text-[10.5px]">
            <i aria-hidden className="size-2 rounded-full bg-current" />
            {t('datasets.manage.adminBadge')}
          </StatusPill>
        </h3>
        <div className="flex flex-wrap items-center gap-2.5 text-[12.5px]">
          <label className="inline-flex items-center gap-1.5">
            <Switch
              checked={d.published}
              disabled={publish.isPending}
              onCheckedChange={togglePublish}
              aria-label="Publish"
            />
            <span className={d.published ? 'text-foreground' : 'text-muted-foreground'}>
              {d.published ? t('datasets.manage.published') : t('datasets.manage.unpublished')}
            </span>
          </label>
          <span className="text-muted-foreground">
            {d.published
              ? `${publishedText(d, userLabel)}${t('datasets.manage.usage', { experiments: experiments ?? '–', runs: runs ?? '–' })}`
              : t('datasets.manage.publishHint')}
          </span>
        </div>
        {d.published && (
          <p className="mt-1.5 text-xs text-warn">{t('datasets.manage.unpublishWarning')}</p>
        )}
      </section>

      <div className="grid grid-cols-[repeat(auto-fit,minmax(280px,1fr))] items-start gap-3">
        <section className="grid gap-3 rounded-lg border bg-card p-4">
          <div className="flex items-baseline gap-2">
            <h2 className="text-sm font-semibold">Details</h2>
            <span className="ml-auto text-xs text-muted-foreground">
              {t('datasets.manage.detailsHint')}
            </span>
          </div>
          <Field>
            <FieldLabel htmlFor="dataset-title">Title</FieldLabel>
            <Input
              id="dataset-title"
              value={title}
              placeholder={d.name}
              onChange={(event) => setTitle(event.target.value)}
            />
            <FieldDescription className="text-xs">
              {t('datasets.manage.titleHint', { name: d.name })}
            </FieldDescription>
          </Field>
          <Field>
            <FieldLabel htmlFor="dataset-description">Description</FieldLabel>
            <Textarea
              id="dataset-description"
              value={description}
              placeholder={d.registry_description}
              onChange={(event) => setDescription(event.target.value)}
            />
            <FieldDescription className="text-xs">
              {t('datasets.manage.descriptionHint')}
            </FieldDescription>
          </Field>
          <Field>
            <FieldLabel htmlFor="dataset-use">{t('datasets.manage.recommendedUse')}</FieldLabel>
            <Textarea
              id="dataset-use"
              value={use}
              onChange={(event) => setUse(event.target.value)}
            />
          </Field>
          <div>
            <Button size="sm" disabled={profile.isPending} onClick={save}>
              Save
            </Button>
          </div>
        </section>

        <section className="rounded-lg border bg-card p-4">
          <h2 className="mb-2 text-sm font-semibold">Version & source</h2>
          <KeyValue>
            <KeyValueRow label="Source">{SOURCE_LABEL[d.source]}</KeyValueRow>
            <KeyValueRow label="Name">
              <span className="font-mono text-xs">{d.name}</span>
            </KeyValueRow>
            <KeyValueRow label="Published version">
              <span className="font-mono text-xs break-all">{d.version}</span>
            </KeyValueRow>
            <KeyValueRow label="Latest version">
              <span className="break-all">{latestText(d)}</span>
            </KeyValueRow>
            <KeyValueRow label="Network">{datasetNetworkText(tasks)}</KeyValueRow>
            <KeyValueRow label="Tasksets">
              {sets
                ? t(
                    archived > 0
                      ? 'datasets.manage.tasksetCountsArchived'
                      : 'datasets.manage.tasksetCounts',
                    {
                      total: sets.length,
                      published: sets.filter((s) => s.published).length,
                      hidden,
                      archived,
                    },
                  )
                : '–'}
            </KeyValueRow>
          </KeyValue>
          <div className="mt-2.5 flex gap-2">
            <Button variant="secondary" size="sm" disabled={refresh.isPending} onClick={reread}>
              Refresh from registry
            </Button>
            {d.source !== 'registry' && (
              <Button variant="secondary" size="sm" onClick={() => setPicking(true)}>
                Select version
              </Button>
            )}
          </div>
          <p className="mt-1.5 text-xs text-muted-foreground">
            {d.source === 'registry'
              ? t('datasets.manage.versionHintRegistry')
              : t('datasets.manage.versionHint')}
          </p>
        </section>
      </div>
      {picking && (
        <SelectVersionDialog
          dataset={d}
          onClose={() => setPicking(false)}
          onPinned={(version) => {
            setPicking(false)
            onFlash(
              t('datasets.manage.versionChanged', {
                name: titleOf(d),
                version: shortVersion(version),
              }),
            )
            onVersion(version)
          }}
        />
      )}
    </>
  )
}

function SelectVersionDialog({
  dataset,
  onClose,
  onPinned,
}: {
  dataset: Dataset
  onClose: () => void
  onPinned: (version: string) => void
}) {
  const { t } = useTranslation()
  const pin = usePinDatasetVersion(dataset.name)
  const [version, setVersion] = useState(dataset.latest_version)
  const wanted = version.trim()
  return (
    <Dialog open onOpenChange={(next) => !next && !pin.isPending && onClose()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle>Select version</DialogTitle>
          <DialogDescription>
            {t('datasets.manage.selectVersionDescription', { name: titleOf(dataset) })}
          </DialogDescription>
        </DialogHeader>
        <Field>
          <FieldLabel htmlFor="dataset-version">Version</FieldLabel>
          <Input
            id="dataset-version"
            value={version}
            autoComplete="off"
            className="font-mono"
            onChange={(event) => setVersion(event.target.value)}
          />
          <FieldDescription>
            {t('datasets.manage.currentAndLatest', {
              current: shortVersion(dataset.version),
              latest: shortVersion(dataset.latest_version),
            })}
          </FieldDescription>
        </Field>
        {pin.error && pin.variables === wanted && (
          <p role="alert" className="text-xs text-crit">
            {pinFailure(pin.error, dataset.source === 'hub', wanted)}
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" disabled={pin.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={!wanted || wanted === dataset.version || pin.isPending}
            onClick={() => pin.mutate(wanted, { onSuccess: () => onPinned(wanted) })}
          >
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
