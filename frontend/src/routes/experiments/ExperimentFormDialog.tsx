import { useState, type FormEvent } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import { ApiError } from '@/api/client'
import {
  useCreateExperiment,
  useExperiments,
  useUpdateExperiment,
  type Experiment,
} from '@/api/queries/experiments'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/Dialog'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import i18n from '@/i18n'
import { focusFirstFieldCaret } from '@/routes/experiments/caretFocus'
import { DialogBody } from '@/routes/experiments/DialogBody'
import { DiscardFooter } from '@/routes/experiments/DiscardFooter'
import { DUPLICATE_NAME } from '@/routes/experiments/messages'
import { useDiscardGuard } from '@/routes/experiments/useDiscardGuard'

function takenBy(experiments: Experiment[], name: string, self?: string) {
  const wanted = name.trim().toLowerCase()
  return experiments.some((e) => e.id !== self && e.name.toLowerCase() === wanted)
}

/** Shown under the name before the list arrives or when it failed. A clash is not ruled out. */
function uncheckedNameOf(error: Error | null) {
  return error
    ? i18n.t('experiments.formDialog.uncheckedFailed', { message: error.message })
    : i18n.t('experiments.formDialog.uncheckedLoading')
}

function failureOf(error: Error) {
  return error instanceof ApiError && error.status === 409 ? DUPLICATE_NAME : error.message
}

type Props = { onClose: () => void } & (
  | {
      mode: 'new'
      onCreated: (experiment: Experiment) => void
      /** Taskset name when opened from Use in New Experiment in Datasets. */
      taskSetName?: string
    }
  | { mode: 'settings'; experiment: Experiment }
)

/** New Experiment and Experiment settings; remounted on every open so values start fresh. */
export function ExperimentFormDialog(props: Props) {
  const { t } = useTranslation()
  const initial =
    props.mode === 'new'
      ? { name: '', description: '' }
      : {
          name: props.experiment.name,
          description: props.experiment.description,
        }
  const [name, setName] = useState(initial.name)
  const [description, setDescription] = useState(initial.description)
  const { data: experiments, error: experimentsError } = useExperiments()
  const self = props.mode === 'settings' ? props.experiment.id : undefined
  const create = useCreateExperiment()
  const update = useUpdateExperiment(self ?? '')
  const mutation = props.mode === 'new' ? create : update

  const dirty = name !== initial.name || description !== initial.description
  const guard = useDiscardGuard(dirty, props.onClose)
  // Settings with an unchanged name needs no new clash check.
  const unchecked =
    name.trim() !== '' &&
    experiments === undefined &&
    (props.mode === 'new' || name.trim() !== initial.name)
  const duplicate =
    name.trim() !== '' && experiments !== undefined && takenBy(experiments, name, self)
  const blocked = name.trim() === '' || unchecked || duplicate

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (blocked || mutation.isPending) return
    const body = { name: name.trim(), description: description.trim() }
    // The form has no notification fields, so a new Experiment keeps the server default.
    if (props.mode === 'new')
      create.mutate({ ...body, notify: true }, { onSuccess: props.onCreated })
    else update.mutate(body, { onSuccess: props.onClose })
  }

  return (
    <Dialog open onOpenChange={(next) => !next && guard.requestClose()}>
      <DialogContent
        className="flex max-h-[calc(100dvh-2rem)] flex-col gap-4 p-5"
        onOpenAutoFocus={focusFirstFieldCaret}
      >
        <DialogHeader>
          <DialogTitle>
            {props.mode === 'new' ? 'New Experiment' : 'Experiment settings'}
          </DialogTitle>
          <DialogDescription>
            {props.mode === 'new' ? (
              t('experiments.formDialog.newDescription')
            ) : (
              <>
                <b className="text-foreground">{props.experiment.name}</b> ·{' '}
                {t('experiments.formDialog.settingsDescription')}
              </>
            )}
          </DialogDescription>
        </DialogHeader>
        <DialogBody id="experiment-form" onSubmit={submit}>
          {props.mode === 'new' && props.taskSetName && (
            <Alert>
              <AlertDescription className="text-foreground">
                <Trans
                  i18nKey="experiments.formDialog.startsWithTaskSet"
                  values={{ name: props.taskSetName }}
                  components={{ b: <b /> }}
                />
              </AlertDescription>
            </Alert>
          )}
          <Field>
            <FieldLabel htmlFor="experiment-name">Name</FieldLabel>
            <Input
              id="experiment-name"
              value={name}
              placeholder={props.mode === 'new' ? 'my-benchmark' : undefined}
              autoComplete="off"
              aria-invalid={duplicate || undefined}
              onChange={(event) => setName(event.target.value)}
            />
            {duplicate && (
              <FieldDescription className="text-crit">{DUPLICATE_NAME}</FieldDescription>
            )}
            {unchecked && (
              <FieldDescription className={experimentsError ? 'text-crit' : undefined}>
                {uncheckedNameOf(experimentsError)}
              </FieldDescription>
            )}
          </Field>
          <Field>
            <FieldLabel htmlFor="experiment-description">Description</FieldLabel>
            <Textarea
              id="experiment-description"
              rows={3}
              value={description}
              placeholder={
                props.mode === 'new'
                  ? t('experiments.formDialog.descriptionPlaceholder')
                  : undefined
              }
              onChange={(event) => setDescription(event.target.value)}
            />
          </Field>
          {mutation.error && (
            <p role="alert" className="text-xs text-crit">
              {failureOf(mutation.error)}
            </p>
          )}
        </DialogBody>
        {guard.asking ? (
          <DiscardFooter onKeep={guard.keepEditing} onDiscard={props.onClose} />
        ) : (
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={guard.requestClose}>
              Cancel
            </Button>
            <Button type="submit" form="experiment-form" disabled={blocked || mutation.isPending}>
              {props.mode === 'new' ? 'Create' : 'Save'}
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  )
}
