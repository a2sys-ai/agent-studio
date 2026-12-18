import { useEffect, useState } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import { ApiError, newRequestId } from '@/api/client'
import {
  useCreateFork,
  useRegisterTrialRollout,
  useRolloutStep,
  type RolloutStep,
  type SpanStep,
} from '@/api/queries/rollouts'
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
import { Field, FieldLabel } from '@/components/ui/field'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { ModelCombobox } from '@/routes/experiments/ModelCombobox'
import {
  callEdited,
  EMPTY_DRAFT,
  KINDS,
  kindsOf,
  LABEL_RUN,
  originalResult,
  toForkRequest,
  withKind,
  withTarget,
  type ForkDraft,
  type ForkKind,
  type ForkPlace,
} from '@/routes/fork/format'
import { forkPath } from '@/routes/runs/paths'

/**
 * Provider part of a model name; submission picks the
 * key by the prefix, as in `openrouter/google/…`.
 */
function providerOf(model: string): string {
  return model.split('/')[0] ?? ''
}

/**
 * Dialog that forks from a Trace step. Opening it registers the trial as a rollout (once)
 * and reads that step of the record to show the original values.
 */
export function ForkDialog({
  runId,
  trial,
  point,
  place,
  onClose,
}: {
  runId: string
  trial: string
  point: SpanStep
  /**
   * Experiment and Run group used to build the new
   * fork's address; the old address is used when unknown
   */
  place?: ForkPlace
  onClose: () => void
}) {
  const { t } = useTranslation()
  const register = useRegisterTrialRollout()
  const rollout = register.data ?? null
  const step = useRolloutStep(rollout?.id ?? null, point)
  const create = useCreateFork()
  const [draft, setDraft] = useState<ForkDraft>(EMPTY_DRAFT)
  const [invalid, setInvalid] = useState<string | null>(null)
  // One key per edit, so double clicks and retries make one fork and a changed edit a new one.
  // The server rejects a different edit under the same key with 422.
  const [idempotencyKey, setIdempotencyKey] = useState(newRequestId)
  const edit = (next: ForkDraft) => {
    setDraft(next)
    setInvalid(null)
    setIdempotencyKey(newRequestId())
  }

  const { mutate: registerTrial } = register
  useEffect(() => {
    registerTrial({ runId, trial })
  }, [registerTrial, runId, trial])

  const submit = () => {
    if (!rollout || !step.data) return
    const built = toForkRequest(step.data, point, draft)
    if ('error' in built) {
      setInvalid(built.error)
      return
    }
    setInvalid(null)
    create.mutate({ rolloutId: rollout.id, request: built.request, idempotencyKey })
  }

  const failure = register.error ?? step.error ?? create.error
  const created = create.data
  const forkRun = created?.labels[LABEL_RUN]

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] w-[min(52rem,calc(100vw-2rem))] flex-col gap-4 overflow-y-auto p-5">
        <DialogHeader>
          <DialogTitle>
            {t('fork.dialog.title', { step: point.step_id })}
            {point.part > 0 && (
              <span className="ml-1.5 text-xs font-normal text-muted-foreground">
                {t('fork.dialog.part', { part: point.part })}
              </span>
            )}
          </DialogTitle>
          <DialogDescription>{t('fork.dialog.description')}</DialogDescription>
        </DialogHeader>

        {failure && (
          <p role="alert" className="text-[13px] text-crit">
            {failure instanceof ApiError ? failure.message : String(failure)}
          </p>
        )}

        {created ? (
          <>
            <p className="text-[13px]">
              <Trans
                i18nKey="fork.dialog.created"
                values={{ status: created.status }}
                components={{
                  status: <span className="font-mono text-xs text-muted-foreground" />,
                }}
              />
            </p>
            <DialogFooter>
              {forkRun && (
                <Button asChild variant="secondary">
                  <Link
                    to={place ? forkPath(place.experiment_id, forkRun) : `/runs/${forkRun}`}
                    onClick={onClose}
                  >
                    {t('fork.dialog.openForkRun')}
                  </Link>
                </Button>
              )}
              <Button onClick={onClose}>{t('fork.dialog.close')}</Button>
            </DialogFooter>
          </>
        ) : step.data && rollout ? (
          <>
            <Editor
              step={step.data}
              draft={draft}
              onChange={edit}
              originalModel={rollout.model}
              provider={providerOf(rollout.model)}
            />
            {invalid && (
              <p role="alert" className="text-[13px] text-crit">
                {invalid}
              </p>
            )}
            <DialogFooter>
              <Button variant="secondary" onClick={onClose}>
                {t('fork.dialog.cancel')}
              </Button>
              <Button onClick={submit} disabled={create.isPending}>
                {create.isPending ? t('fork.dialog.submitting') : t('fork.dialog.submit')}
              </Button>
            </DialogFooter>
          </>
        ) : (
          !failure && (
            <p className="text-[13px] text-muted-foreground">{t('fork.dialog.loading')}</p>
          )
        )}
      </DialogContent>
    </Dialog>
  )
}

function Editor({
  step,
  draft,
  onChange,
  originalModel,
  provider,
}: {
  step: RolloutStep
  draft: ForkDraft
  onChange: (draft: ForkDraft) => void
  originalModel: string
  provider: string
}) {
  const { t } = useTranslation()
  const allowed = kindsOf(step)
  const edited = draft.kind === 'tool' && callEdited(step, draft)

  return (
    <div className="grid gap-4">
      <Field>
        <FieldLabel>{t('fork.dialog.kind')}</FieldLabel>
        <Segmented
          aria-label={t('fork.dialog.kind')}
          value={draft.kind}
          onValueChange={(kind) => onChange(withKind(step, draft, kind as ForkKind))}
        >
          {KINDS.map(({ kind, labelKey }) => (
            <SegmentedItem
              key={kind}
              value={kind}
              disabled={!allowed.includes(kind)}
              title={allowed.includes(kind) ? undefined : t('fork.dialog.nothingToEdit')}
            >
              {t(labelKey)}
            </SegmentedItem>
          ))}
        </Segmented>
      </Field>

      {draft.kind === 'tool' && step.tool_calls.length > 1 && (
        <Field>
          <FieldLabel htmlFor="fork-target">{t('fork.dialog.target')}</FieldLabel>
          <Select
            value={draft.target}
            onValueChange={(target) => onChange(withTarget(step, draft, target))}
          >
            <SelectTrigger id="fork-target" aria-label={t('fork.dialog.target')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {step.tool_calls.map((call) => (
                <SelectItem key={call.tool_call_id} value={call.tool_call_id}>
                  {call.function_name} ({call.tool_call_id})
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
      )}

      {draft.kind === 'tool' && (
        <>
          <div className="grid grid-cols-2 gap-3 max-[720px]:grid-cols-1">
            <Field>
              <FieldLabel htmlFor="fork-call">{t('fork.dialog.callArguments')}</FieldLabel>
              <Textarea
                id="fork-call"
                rows={8}
                spellCheck={false}
                value={draft.call}
                onChange={(event) => {
                  const next = { ...draft, call: event.target.value }
                  // Editing the call continues from re-running that
                  // command, so the result field keeps the original.
                  onChange(
                    callEdited(step, next)
                      ? { ...next, result: originalResult(step, draft.target) }
                      : next,
                  )
                }}
                className="font-mono"
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="fork-result">{t('fork.dialog.result')}</FieldLabel>
              <Textarea
                id="fork-result"
                rows={8}
                spellCheck={false}
                disabled={edited}
                value={draft.result}
                onChange={(event) => onChange({ ...draft, result: event.target.value })}
                className="font-mono"
              />
            </Field>
          </div>
          <p className="text-xs text-balance break-keep text-muted-foreground">
            {edited ? t('fork.dialog.callEditedHint') : t('fork.dialog.toolHint')}
          </p>
        </>
      )}

      {draft.kind === 'append_user_message' && (
        <Field>
          <FieldLabel htmlFor="fork-message">{t('fork.dialog.message')}</FieldLabel>
          <Textarea
            id="fork-message"
            rows={4}
            value={draft.message}
            placeholder={t('fork.dialog.messagePlaceholder')}
            onChange={(event) => onChange({ ...draft, message: event.target.value })}
          />
        </Field>
      )}

      <Field>
        <FieldLabel htmlFor="fork-model">{t('fork.dialog.model')}</FieldLabel>
        <ModelCombobox
          id="fork-model"
          provider={provider}
          value={draft.model}
          onChange={(model) => onChange({ ...draft, model })}
          placeholder={t('fork.dialog.modelPlaceholder', { model: originalModel })}
        />
      </Field>

      <Field orientation="horizontal">
        <Checkbox
          id="fork-strict"
          checked={draft.strict}
          onCheckedChange={(checked) => onChange({ ...draft, strict: checked === true })}
        />
        <FieldLabel htmlFor="fork-strict">{t('fork.dialog.strict')}</FieldLabel>
      </Field>
    </div>
  )
}
