import { Check, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import {
  useCreateCompareReport,
  useDeleteCompareReport,
  useUpdateCompareReport,
  type CompareReport,
  type PrimaryMetric,
} from '@/api/queries/compareReports'
import { TipLabel } from '@/components/InfoTip'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogImpact,
  DialogImpactRow,
  DialogTitle,
} from '@/components/Dialog'
import { MarkdownBody } from '@/components/MarkdownBody'
import { Button } from '@/components/ui/button'
import { Field, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { DiscardFooter } from '@/routes/experiments/DiscardFooter'
import { useDiscardGuard } from '@/routes/experiments/useDiscardGuard'
import { REPORT_METRIC, reportMetricLabel, SUB } from '@/routes/experiments/compare/labels'
import { continuousScoringOf } from '@/routes/runs/scoring'
import {
  groupNameOf,
  type CompareOrder,
  type CompareSetup,
} from '@/routes/experiments/compare/selection'

/** Radix Select does not accept an empty string, so this value stands for no Baseline. */
const NO_BASELINE = '__none__'

/** Save report, or Edit report when a report is open, where the Baseline can change too. */
export function ReportDialog({
  experimentId,
  report,
  setup,
  order,
  layout,
  onSaved,
  onClose,
}: {
  experimentId: string
  report: CompareReport | null
  setup: CompareSetup
  order: CompareOrder
  layout: (baseline: string | null) => Pick<CompareReport, 'groups' | 'base_group' | 'task_filter'>
  onSaved: (saved: CompareReport, baseline?: string | null) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const create = useCreateCompareReport()
  const update = useUpdateCompareReport()
  const pending = create.isPending || update.isPending
  const error = create.error ?? update.error
  const [title, setTitle] = useState(report?.title ?? '')
  const [question, setQuestion] = useState(report?.question ?? '')
  const [metric, setMetric] = useState<PrimaryMetric>(report?.primary_metric ?? 'success_rate')
  const continuous =
    continuousScoringOf(order.ids.flatMap((id) => order.variants.get(id)?.repeats ?? [])) !== null
  const [notes, setNotes] = useState(report?.description ?? '')
  const [baseline, setBaseline] = useState(order.base?.id ?? NO_BASELINE)
  const [preview, setPreview] = useState(false)
  const initialBaseline = order.base?.id ?? NO_BASELINE
  const dirty =
    title !== (report?.title ?? '') ||
    question !== (report?.question ?? '') ||
    metric !== (report?.primary_metric ?? 'success_rate') ||
    notes !== (report?.description ?? '') ||
    baseline !== initialBaseline
  const guard = useDiscardGuard(dirty, onClose)
  const checked = order.ids.filter((id) => order.checked.includes(id))
  const chosenBase = report
    ? baseline === NO_BASELINE
      ? null
      : order.variants.get(baseline)
    : order.base

  const submit = () => {
    const fields = {
      title: title.trim(),
      question: question.trim(),
      primary_metric: metric,
      description: notes,
    }
    if (report) {
      const base = baseline === NO_BASELINE ? null : baseline
      update.mutate(
        { id: report.id, ...fields, ...layout(base) },
        {
          onSuccess: (saved) => {
            onSaved(saved, base)
            onClose()
          },
        },
      )
    } else {
      create.mutate(
        { experiment_id: experimentId, ...fields, ...layout(order.base?.id ?? null) },
        {
          onSuccess: (saved) => {
            onSaved(saved)
            onClose()
          },
        },
      )
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !pending && guard.requestClose()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle>{report ? 'Edit report' : 'Save report'}</DialogTitle>
          <DialogDescription>
            {t('experiments.report.description', {
              count: checked.length,
              baseline: chosenBase ? groupNameOf(setup, chosenBase) : t('experiments.report.none'),
            })}
          </DialogDescription>
        </DialogHeader>
        <FieldGroup>
          <Field>
            <FieldLabel htmlFor="rp-title">Title</FieldLabel>
            <Input
              id="rp-title"
              placeholder={t('experiments.report.titlePlaceholder')}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="rp-q">Question</FieldLabel>
            <Input
              id="rp-q"
              placeholder={t('experiments.report.questionPlaceholder')}
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
            />
          </Field>
          <Field>
            <TipLabel htmlFor="rp-metric" tip={t('experiments.report.metricTip')}>
              Primary metric
            </TipLabel>
            <Select value={metric} onValueChange={(value) => setMetric(value as PrimaryMetric)}>
              <SelectTrigger id="rp-metric">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(Object.keys(REPORT_METRIC) as PrimaryMetric[]).map((key) => (
                  <SelectItem key={key} value={key}>
                    {reportMetricLabel(key, continuous)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          {report && (
            <Field>
              <FieldLabel htmlFor="rp-base">Baseline</FieldLabel>
              <Select value={baseline} onValueChange={setBaseline}>
                <SelectTrigger id="rp-base">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NO_BASELINE}>{t('experiments.report.none')}</SelectItem>
                  {checked.map((id) => (
                    <SelectItem key={id} value={id}>
                      {groupNameOf(setup, order.variants.get(id)!)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          )}
          <Field>
            <div className="flex items-center justify-between gap-2">
              <TipLabel htmlFor="rp-notes" tip={t('experiments.report.notesTip')}>
                Notes
              </TipLabel>
              <span className="flex items-center gap-1.5">
                <span className={SUB}>Markdown</span>
                <Segmented
                  size="sm"
                  aria-label="Notes"
                  value={preview ? 'preview' : 'write'}
                  onValueChange={(value) => setPreview(value === 'preview')}
                >
                  <SegmentedItem value="write">Write</SegmentedItem>
                  <SegmentedItem value="preview">Preview</SegmentedItem>
                </Segmented>
              </span>
            </div>
            <Textarea
              id="rp-notes"
              rows={5}
              hidden={preview}
              value={notes}
              onChange={(event) => setNotes(event.target.value)}
            />
            {preview && (
              <div className="min-h-24 rounded-lg border bg-card px-2.5 py-2 text-[13px]">
                {notes.trim() ? (
                  <MarkdownBody>{notes}</MarkdownBody>
                ) : (
                  <span className={SUB}>{t('experiments.report.nothingToPreview')}</span>
                )}
              </div>
            )}
          </Field>
        </FieldGroup>
        {error && (
          <p role="alert" className="text-xs text-crit">
            {error.message}
          </p>
        )}
        {guard.asking ? (
          <DiscardFooter onKeep={guard.keepEditing} onDiscard={onClose} />
        ) : (
          <DialogFooter>
            <Button variant="secondary" disabled={pending} onClick={guard.requestClose}>
              Cancel
            </Button>
            <Button disabled={!title.trim() || pending} onClick={submit}>
              {report ? 'Save changes' : 'Save'}
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  )
}

export function DeleteReportDialog({
  report,
  onDeleted,
  onClose,
}: {
  report: CompareReport
  onDeleted: () => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const remove = useDeleteCompareReport()
  return (
    <Dialog open onOpenChange={(open) => !open && !remove.isPending && onClose()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle>{t('experiments.deleteReport.title')}</DialogTitle>
          <DialogDescription>
            <Trans
              i18nKey="experiments.deleteReport.description"
              components={{
                title: <b className="font-semibold text-foreground">{report.title}</b>,
              }}
            />
          </DialogDescription>
        </DialogHeader>
        <DialogImpact className="border">
          <DialogImpactRow
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Trash2 aria-hidden className="size-3.5 text-crit" />
                <b className="font-semibold text-crit">{t('experiments.deleteReport.goneLabel')}</b>
              </span>
            }
          >
            {t('experiments.deleteReport.gone')}
          </DialogImpactRow>
          <DialogImpactRow
            label={
              <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap">
                <Check aria-hidden className="size-3.5 text-good" />
                <b className="font-semibold text-good">{t('experiments.deleteReport.keptLabel')}</b>
              </span>
            }
          >
            {t('experiments.deleteReport.kept')}
          </DialogImpactRow>
        </DialogImpact>
        {remove.error && (
          <p role="alert" className="text-xs text-crit">
            {remove.error.message}
          </p>
        )}
        <DialogFooter>
          <Button variant="secondary" disabled={remove.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="danger"
            disabled={remove.isPending}
            onClick={() =>
              remove.mutate(report.id, {
                onSuccess: () => {
                  onDeleted()
                  onClose()
                },
              })
            }
          >
            Delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
