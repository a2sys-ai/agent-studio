import { ArrowRight, TriangleAlert } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'

import { ApiError } from '@/api/client'
import {
  refusalsOf,
  runtimeLabel,
  runtimeOf,
  DEFAULT_RUNTIME,
  RUNTIME_GROUPS,
  UNLISTED_RUNTIMES,
  useAddAgents,
  useBranches,
  useCreateAgent,
  useDeleteAgent,
  useRestoreAgent,
  useRuntimes,
  useSharedAgents,
  useUpdateAgent,
  type Agent,
  type AgentLinkRefusal,
  type SharedAgent,
} from '@/api/queries/agents'
import type { Experiment } from '@/api/queries/experiments'
import { ChipsInput } from '@/components/ChipsInput'
import { TipLabel } from '@/components/InfoTip'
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
import { Checkbox } from '@/components/ui/checkbox'
import { Empty, EmptyContent, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { SearchInput } from '@/components/ui/search-input'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { StatusPill } from '@/components/ui/status-pill'
import { Textarea } from '@/components/ui/textarea'
import i18n from '@/i18n'
import { cn } from '@/lib/utils'
import {
  DEFAULT_ENTRY_FILE,
  ENTRY_FILE_HINT_KEY,
  PACKAGE_DIR_HINT_KEY,
} from '@/routes/agents/lib/agent'
import { focusFirstFieldCaret } from '@/routes/experiments/caretFocus'
import { DialogBody } from '@/routes/experiments/DialogBody'
import { DiscardFooter } from '@/routes/experiments/DiscardFooter'
import { agentIdentityOf, personOf } from '@/routes/experiments/stats'
import { UNFINISHED_RUNS } from '@/routes/experiments/messages'
import { useDiscardGuard } from '@/routes/experiments/useDiscardGuard'

/**
 * Same as the server limit in models/agent.py; checked on input since the server would answer 422.
 */
const MAX_LABELS = 20
const MAX_LABEL_LENGTH = 50

/**
 * Same as the server's `AGENT_NAME_PATTERN` and `AGENT_NAME_MAX`
 * (models/agent.py), checked on input to avoid a 422.
 */
const AGENT_NAME_PATTERN = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/
const AGENT_NAME_MAX = 50

function nameErrorOf(name: string, shared: SharedAgent[] | undefined, selfId?: string) {
  if (!name) return ''
  if (name.length > AGENT_NAME_MAX)
    return i18n.t('experiments.agentDialogs.nameTooLong', { max: AGENT_NAME_MAX })
  if (!AGENT_NAME_PATTERN.test(name)) return i18n.t('experiments.agentDialogs.namePattern')
  if (shared?.some((agent) => agent.name === name && agent.id !== selfId))
    return i18n.t('experiments.agentDialogs.nameTaken')
  return ''
}

/** Before the list arrives, or if it failed, a name clash is unknown. Say so under the name and block submit. */
function uncheckedNameOf(shared: { data: SharedAgent[] | undefined; error: Error | null }) {
  if (shared.data) return ''
  return shared.error
    ? i18n.t('experiments.agentDialogs.nameUncheckedFailed', { message: shared.error.message })
    : i18n.t('experiments.agentDialogs.nameUncheckedLoading')
}

function NameField({
  id,
  value,
  error,
  unchecked,
  placeholder,
  onChange,
}: {
  id: string
  value: string
  error: string
  /** Note shown while a name clash is still unknown. */
  unchecked: string
  placeholder?: string
  onChange: (value: string) => void
}) {
  const { t } = useTranslation()
  return (
    <Field>
      <TipLabel htmlFor={id} tip={t('experiments.agentDialogs.nameHint', { max: AGENT_NAME_MAX })}>
        Name
      </TipLabel>
      <Input
        id={id}
        value={value}
        placeholder={placeholder}
        autoComplete="off"
        spellCheck={false}
        maxLength={AGENT_NAME_MAX}
        aria-invalid={error ? true : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
      {error && <FieldDescription className="text-crit">{error}</FieldDescription>}
      {!error && unchecked && <FieldDescription>{unchecked}</FieldDescription>}
    </Field>
  )
}

function normalizeRepo(value: string) {
  return value
    .trim()
    .replace(/^(?:https?:\/\/)?(?:www\.)?github\.com\//, '')
    .replace(/\.git$/, '')
    .replace(/\/+$/, '')
}

function LabelsField({
  id,
  labels,
  onChange,
}: {
  id: string
  labels: string[]
  onChange: (labels: string[]) => void
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState('')
  const add = () => {
    const label = draft.trim()
    setDraft('')
    if (!label || labels.includes(label) || labels.length >= MAX_LABELS) return
    onChange([...labels, label])
  }
  return (
    <Field>
      <TipLabel htmlFor={id} tip={t('experiments.agentDialogs.labelsHint')}>
        Labels (optional)
      </TipLabel>
      <ChipsInput
        id={id}
        label="Labels (optional)"
        values={labels}
        draft={draft}
        onDraftChange={setDraft}
        onAdd={add}
        onRemove={(label) => onChange(labels.filter((l) => l !== label))}
        removeLabel={(label) => `Remove label ${label}`}
        placeholder="baseline"
        maxLength={MAX_LABEL_LENGTH}
        color="gray"
        compact
      />
    </Field>
  )
}

function DescriptionField({
  id,
  value,
  onChange,
}: {
  id: string
  value: string
  onChange: (value: string) => void
}) {
  return (
    <Field>
      <FieldLabel htmlFor={id}>Description (optional)</FieldLabel>
      <Textarea
        id={id}
        rows={2}
        maxLength={2000}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </Field>
  )
}

/**
 * Why registration was rejected; server messages are in English, so text is chosen by status code.
 */
function refusalOf(error: Error) {
  if (error instanceof ApiError && error.status === 409) {
    return i18n.t('experiments.agentDialogs.createConflict')
  }
  if (error instanceof ApiError && error.status === 422) {
    return i18n.t('experiments.agentDialogs.repoOrBranchNotFound')
  }
  return error.message
}

/** Server messages are in English, so text is chosen by reason. */
function pickRefusalOf(refusal: AgentLinkRefusal, name: string) {
  if (refusal.reason === 'already_added')
    return i18n.t('experiments.agentDialogs.pickAlreadyAdded', { name })
  if (refusal.reason === 'archived')
    return i18n.t('experiments.agentDialogs.pickArchived', { name })
  return i18n.t('experiments.agentDialogs.pickGone', { name })
}

/**
 * Add agent. State lives here so values persist when switching between New agent and
 * Choose existing. Remounted on every open.
 */
export function AddAgentDialog({
  experiment,
  onClose,
  onLinked,
}: {
  experiment: Experiment
  onClose: () => void
  onLinked: (names: string[]) => void
}) {
  const { t } = useTranslation()
  const runtimes = useRuntimes()
  const shared = useSharedAgents()
  const create = useCreateAgent(experiment.id)
  const link = useAddAgents(experiment.id)
  const restore = useRestoreAgent(experiment.id)
  const [mode, setMode] = useState<'new' | 'pick'>('new')
  const [name, setName] = useState('')
  const [runtimeName, setRuntimeName] = useState('')
  const [repoText, setRepoText] = useState('')
  const [branch, setBranch] = useState('')
  const [packageDir, setPackageDir] = useState('')
  const [entryFile, setEntryFile] = useState(DEFAULT_ENTRY_FILE)
  const [labels, setLabels] = useState<string[]>([])
  const [description, setDescription] = useState('')
  const [picked, setPicked] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [pickErrors, setPickErrors] = useState<string[]>([])

  // The default runtime is not the first row of the server's list, so it is named here.
  const chosen = runtimeName || DEFAULT_RUNTIME
  const runtime = runtimeOf(runtimes.data, chosen)
  const requiresRepo = runtime?.requires_repo ?? false
  const takesEntryFile = runtime?.takes_entry_file ?? false
  const repo = normalizeRepo(repoText)
  const branches = useBranches(requiresRepo ? repo : '')
  const repoMissing = branches.error instanceof ApiError && branches.error.status === 422
  const branchesFailed = branches.isError && !repoMissing && branches.data === undefined
  const nameError = nameErrorOf(name.trim(), shared.data)
  const unchecked = name.trim() !== '' && nameError === '' ? uncheckedNameOf(shared) : ''

  const dirty =
    name !== '' ||
    runtimeName !== '' ||
    repoText !== '' ||
    packageDir !== '' ||
    entryFile !== DEFAULT_ENTRY_FILE ||
    labels.length > 0 ||
    description !== '' ||
    picked.length > 0
  const guard = useDiscardGuard(dirty, onClose)
  const ready =
    name.trim() !== '' &&
    nameError === '' &&
    unchecked === '' &&
    runtime !== undefined &&
    (!requiresRepo || branch !== '')

  let repoHint: { text: string; tone?: 'good' | 'crit' } | null = null
  if (repo && branches.isFetching)
    repoHint = { text: t('experiments.agentDialogs.branchesLoading') }
  else if (repoMissing)
    repoHint = { text: t('experiments.agentDialogs.repoNotFound'), tone: 'crit' }
  else if (branchesFailed)
    repoHint = { text: t('experiments.agentDialogs.branchesFailed'), tone: 'crit' }
  else if (repo && branches.data)
    repoHint = {
      text: t('experiments.agentDialogs.branchesLoaded', { count: branches.data.length }),
      tone: 'good',
    }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready || create.isPending) return
    create.mutate(
      {
        name: name.trim(),
        runtime: chosen,
        repo: requiresRepo ? repo : '',
        branch: requiresRepo ? branch : '',
        package_dir: requiresRepo ? packageDir.trim() : '',
        entry_file: requiresRepo && takesEntryFile ? entryFile.trim() : '',
        labels,
        description: description.trim(),
      },
      { onSuccess: onClose },
    )
  }

  const linkOf = (agent: SharedAgent) => agent.links.find((l) => l.experiment_id === experiment.id)
  const needle = query.trim().toLowerCase()
  const candidates = shared.data ?? []
  const rows = candidates.filter(
    (agent) =>
      !needle ||
      [agent.name, agent.creator, agent.runtime, agent.repo, agent.branch]
        .join(' ')
        .toLowerCase()
        .includes(needle),
  )
  const unlinked = candidates.filter((agent) => !linkOf(agent))

  const tick = (id: string) => {
    setPickErrors([])
    setPicked((now) => (now.includes(id) ? now.filter((x) => x !== id) : [...now, id]))
  }

  const pick = () => {
    if (picked.length === 0 || link.isPending) return
    const nameOf = new Map(candidates.map((agent) => [agent.id, agent.name]))
    link.mutate(picked, {
      onSuccess: (agents) => onLinked(agents.map((agent) => agent.name)),
      onError: (error) => {
        const refused = refusalsOf(error)
        if (refused.length === 0) {
          setPickErrors([error.message])
          return
        }
        setPicked((now) => now.filter((id) => !refused.some((r) => r.agent_id === id)))
        setPickErrors(refused.map((r) => pickRefusalOf(r, nameOf.get(r.agent_id) ?? r.agent_id)))
      },
    })
  }

  return (
    <Dialog open onOpenChange={(next) => !next && guard.requestClose()}>
      <DialogContent
        className="flex max-h-[calc(100dvh-2rem)] w-[min(36rem,calc(100vw-2rem))] flex-col gap-4 p-5"
        onOpenAutoFocus={focusFirstFieldCaret}
      >
        <DialogHeader>
          <DialogTitle>Add agent</DialogTitle>
          <DialogDescription>
            {t('experiments.agentDialogs.addDescription', { experiment: experiment.name })}
          </DialogDescription>
        </DialogHeader>
        <Segmented
          aria-label={t('experiments.agentDialogs.addMode')}
          className="w-fit shrink-0"
          value={mode}
          onValueChange={(value) => setMode(value as 'new' | 'pick')}
        >
          <SegmentedItem value="new">New agent</SegmentedItem>
          <SegmentedItem value="pick">Choose existing</SegmentedItem>
        </Segmented>
        {mode === 'new' ? (
          <DialogBody id="add-agent-form" onSubmit={submit}>
            <NameField
              id="add-agent-name"
              value={name}
              error={nameError}
              unchecked={unchecked}
              placeholder="my-harness"
              onChange={setName}
            />
            <Field>
              <TipLabel htmlFor="add-agent-runtime" tip={t('experiments.agentDialogs.runtimeHint')}>
                Runtime
              </TipLabel>
              <Select
                value={chosen}
                onValueChange={(value) => {
                  setRuntimeName(value)
                  create.reset()
                }}
              >
                <SelectTrigger id="add-agent-runtime">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {RUNTIME_GROUPS.map((group) => {
                    const listed = (runtimes.data ?? []).filter(
                      (r) =>
                        r.requires_repo === group.requiresRepo &&
                        !UNLISTED_RUNTIMES.includes(r.name),
                    )
                    if (listed.length === 0) return null
                    return (
                      <SelectGroup key={group.title}>
                        <SelectLabel>{group.title}</SelectLabel>
                        {listed.map((r) => (
                          <SelectItem key={r.name} value={r.name}>
                            {runtimeLabel(r.name)}
                          </SelectItem>
                        ))}
                      </SelectGroup>
                    )
                  })}
                </SelectContent>
              </Select>
              {runtimes.isError && (
                <FieldDescription className="text-crit">
                  {t('experiments.agentDialogs.runtimesFailed')}
                </FieldDescription>
              )}
            </Field>
            {requiresRepo && (
              <>
                <Field>
                  <TipLabel htmlFor="add-agent-repo" tip={t('experiments.agentDialogs.repoHint')}>
                    GitHub repo
                  </TipLabel>
                  <Input
                    id="add-agent-repo"
                    value={repoText}
                    placeholder="owner/repo"
                    autoComplete="off"
                    spellCheck={false}
                    aria-invalid={repoMissing || undefined}
                    onChange={(event) => {
                      setRepoText(event.target.value)
                      setBranch('')
                      create.reset()
                    }}
                  />
                  {repoHint && (
                    <FieldDescription
                      className={cn(
                        repoHint.tone === 'crit' && 'text-crit',
                        repoHint.tone === 'good' && 'text-good',
                      )}
                    >
                      {repoHint.text}
                    </FieldDescription>
                  )}
                </Field>
                <Field>
                  <FieldLabel htmlFor="add-agent-branch">Branch</FieldLabel>
                  <Select
                    value={branch}
                    disabled={!branches.data || repoMissing}
                    onValueChange={(value) => {
                      setBranch(value)
                      create.reset()
                    }}
                  >
                    <SelectTrigger id="add-agent-branch">
                      <SelectValue
                        placeholder={
                          branches.data || branchesFailed
                            ? t('experiments.agentDialogs.branchPlaceholder')
                            : t('experiments.agentDialogs.repoFirst')
                        }
                      />
                    </SelectTrigger>
                    <SelectContent>
                      {(branches.data ?? []).map((b) => (
                        <SelectItem key={b} value={b}>
                          {b}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
                <Field>
                  <TipLabel htmlFor="add-agent-package-dir" tip={t(PACKAGE_DIR_HINT_KEY)}>
                    Package Dir (optional)
                  </TipLabel>
                  <Input
                    id="add-agent-package-dir"
                    value={packageDir}
                    placeholder="python"
                    maxLength={200}
                    autoComplete="off"
                    spellCheck={false}
                    onChange={(event) => setPackageDir(event.target.value)}
                  />
                </Field>
                {takesEntryFile && (
                  <Field>
                    <TipLabel htmlFor="add-agent-entry-file" tip={t(ENTRY_FILE_HINT_KEY)}>
                      Entry file
                    </TipLabel>
                    <Input
                      id="add-agent-entry-file"
                      value={entryFile}
                      placeholder={DEFAULT_ENTRY_FILE}
                      maxLength={200}
                      autoComplete="off"
                      spellCheck={false}
                      onChange={(event) => setEntryFile(event.target.value)}
                    />
                  </Field>
                )}
              </>
            )}
            <LabelsField id="add-agent-labels" labels={labels} onChange={setLabels} />
            <DescriptionField
              id="add-agent-description"
              value={description}
              onChange={setDescription}
            />
            {create.error && (
              <Alert tone="crit">
                <AlertDescription>{refusalOf(create.error)}</AlertDescription>
              </Alert>
            )}
          </DialogBody>
        ) : (
          <div className="grid min-h-0 gap-3">
            <SearchInput
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onClear={() => setQuery('')}
              aria-label={t('experiments.agentDialogs.searchLabel')}
              title={t('experiments.agentDialogs.searchTitle')}
              placeholder="Search agents"
              className="w-[220px]"
            />
            <div className="grid max-h-[340px] [grid-template-columns:minmax(0,1fr)] gap-1.5 overflow-y-auto">
              {shared.isPending || shared.isError ? null : rows.length === 0 ? (
                <Empty size="sm" className="rounded-md border py-6">
                  {unlinked.length ? (
                    <>
                      <EmptyTitle>{t('experiments.agentDialogs.noMatchTitle')}</EmptyTitle>
                      <EmptyDescription>
                        {t('experiments.agentDialogs.noMatchDescription')}
                      </EmptyDescription>
                    </>
                  ) : (
                    <>
                      <EmptyTitle>{t('experiments.agentDialogs.noneTitle')}</EmptyTitle>
                      <EmptyDescription>
                        {t('experiments.agentDialogs.noneDescription')}
                      </EmptyDescription>
                      <EmptyContent>
                        <Button variant="secondary" size="sm" onClick={() => setMode('new')}>
                          New agent
                        </Button>
                      </EmptyContent>
                    </>
                  )}
                </Empty>
              ) : (
                rows.map((agent) => {
                  const here = linkOf(agent)
                  const elsewhere = agent.links.length - (here ? 1 : 0)
                  const id = `pick-${agent.id}`
                  return (
                    <div
                      key={agent.id}
                      className="flex items-center gap-2 rounded-md border px-2.5 py-1.5"
                    >
                      <Checkbox
                        id={id}
                        checked={!here && picked.includes(agent.id)}
                        disabled={Boolean(here)}
                        onCheckedChange={() => tick(agent.id)}
                      />
                      <label htmlFor={id} className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-center gap-1.5 text-[13px]">
                          <b className={cn(here && 'text-muted-foreground')}>{agent.name}</b>
                          <span className="text-xs text-muted-foreground">
                            {personOf(agent.creator)}
                          </span>
                        </span>
                        <span className="block truncate font-mono text-xs text-muted-foreground">
                          {agentIdentityOf(agent)}
                        </span>
                      </label>
                      <span className="flex shrink-0 items-center gap-1.5 text-xs whitespace-nowrap text-muted-foreground">
                        {here?.archived_at ? (
                          <>
                            <StatusPill tone="warn">Archived</StatusPill>
                            <Button
                              variant="secondary"
                              size="xs"
                              disabled={restore.isPending}
                              onClick={() =>
                                restore.mutate(agent.id, {
                                  onError: (error) => setPickErrors([error.message]),
                                })
                              }
                            >
                              Restore
                            </Button>
                          </>
                        ) : here ? (
                          t('experiments.agentDialogs.alreadyAdded')
                        ) : (
                          t('experiments.agentDialogs.usedElsewhere', { count: elsewhere })
                        )}
                      </span>
                    </div>
                  )
                })
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              {t('experiments.agentDialogs.sharedNote')}
            </p>
            {shared.isError && (
              <Alert tone="crit">
                <AlertDescription>
                  {t('experiments.agentDialogs.listFailed', { message: shared.error.message })}
                </AlertDescription>
              </Alert>
            )}
            {pickErrors.length > 0 && (
              <Alert tone="crit">
                <AlertDescription>
                  {pickErrors.map((text) => (
                    <span key={text} className="block">
                      {text}
                    </span>
                  ))}
                </AlertDescription>
              </Alert>
            )}
          </div>
        )}
        {guard.asking ? (
          <DiscardFooter onKeep={guard.keepEditing} onDiscard={onClose} />
        ) : (
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={guard.requestClose}>
              Cancel
            </Button>
            {mode === 'new' ? (
              <Button type="submit" form="add-agent-form" disabled={!ready || create.isPending}>
                Add agent
              </Button>
            ) : (
              <Button disabled={picked.length === 0 || link.isPending} onClick={pick}>
                {picked.length > 1 ? `Add ${picked.length} agents` : 'Add agent'}
              </Button>
            )}
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  )
}

/** Edit agent. repo and branch (runtime for runtimes without a repo) cannot change. */
export function EditAgentDialog({ agent, onClose }: { agent: Agent; onClose: () => void }) {
  const { t } = useTranslation()
  const runtimes = useRuntimes()
  const shared = useSharedAgents()
  const update = useUpdateAgent(agent.experiment_id, agent.id)
  const [name, setName] = useState(agent.name)
  const [packageDir, setPackageDir] = useState(agent.package_dir)
  const [entryFile, setEntryFile] = useState(agent.entry_file)
  const [labels, setLabels] = useState(agent.labels)
  const [description, setDescription] = useState(agent.description)
  const runtime = runtimeOf(runtimes.data, agent.runtime)
  // Until the list loads, decide from the stored row: an agent registered from a repo has one.
  const requiresRepo = runtime?.requires_repo ?? agent.repo !== ''
  const takesEntryFile = runtime?.takes_entry_file ?? agent.entry_file !== ''
  const dirty =
    name !== agent.name ||
    packageDir !== agent.package_dir ||
    entryFile !== agent.entry_file ||
    labels.join('\n') !== agent.labels.join('\n') ||
    description !== agent.description
  const guard = useDiscardGuard(dirty, onClose)
  const newDir = packageDir.trim()
  const path = (p: string) =>
    p ? <span className="font-mono">{p}</span> : t('experiments.agentDialogs.repoRoot')
  const nameError = nameErrorOf(name.trim(), shared.data, agent.id)
  // An unchanged name needs no new clash check.
  const unchecked = name.trim() !== agent.name && nameError === '' ? uncheckedNameOf(shared) : ''
  const others = (shared.data?.find((a) => a.id === agent.id)?.links ?? [])
    .filter((l) => l.experiment_id !== agent.experiment_id)
    .map((l) => l.experiment_name)
  const savable = name.trim() !== '' && nameError === '' && unchecked === '' && !update.isPending

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!savable) return
    update.mutate(
      {
        name: name.trim(),
        package_dir: requiresRepo ? newDir : '',
        entry_file: requiresRepo && takesEntryFile ? entryFile.trim() : '',
        labels,
        description: description.trim(),
      },
      { onSuccess: onClose },
    )
  }

  const locked: [string, string][] = agent.repo
    ? [
        ['repo', agent.repo],
        ['branch', agent.branch],
      ]
    : [['runtime', agent.runtime]]

  return (
    <Dialog open onOpenChange={(next) => !next && guard.requestClose()}>
      <DialogContent
        className="flex max-h-[calc(100dvh-2rem)] flex-col gap-4 p-5"
        onOpenAutoFocus={focusFirstFieldCaret}
      >
        <DialogHeader>
          <DialogTitle>Edit agent</DialogTitle>
          <DialogDescription>{agentIdentityOf(agent)}</DialogDescription>
        </DialogHeader>
        <DialogBody id="edit-agent-form" className="auto-rows-min" onSubmit={submit}>
          {others.length > 0 && (
            <Alert tone="info">
              <AlertDescription>
                {t('experiments.agentDialogs.sharedWarning', {
                  count: others.length,
                  names: others.join(', '),
                })}
              </AlertDescription>
            </Alert>
          )}
          <NameField
            id="edit-agent-name"
            value={name}
            error={nameError}
            unchecked={unchecked}
            onChange={setName}
          />
          <div className="overflow-hidden rounded-md border">
            <div className="flex items-center justify-between gap-2 border-b bg-muted/50 px-2.5 py-2">
              <span className="text-[13px] font-semibold">
                {agent.repo ? 'repo · branch' : 'runtime'}
              </span>
              <StatusPill tone="muted">Locked</StatusPill>
            </div>
            <KeyValue className="rounded-none border-0">
              {locked.map(([label, value]) => (
                <KeyValueRow key={label} label={label}>
                  <span className="font-mono text-muted-foreground">{value}</span>
                </KeyValueRow>
              ))}
            </KeyValue>
            <p className="border-t px-2.5 py-2 text-xs text-muted-foreground">
              {t('experiments.agentDialogs.lockedNote')}
            </p>
          </div>
          {requiresRepo && (
            <>
              <Field>
                <TipLabel htmlFor="edit-agent-package-dir" tip={t(PACKAGE_DIR_HINT_KEY)}>
                  Package Dir (optional)
                </TipLabel>
                <Input
                  id="edit-agent-package-dir"
                  value={packageDir}
                  placeholder="python"
                  maxLength={200}
                  autoComplete="off"
                  onChange={(event) => setPackageDir(event.target.value)}
                />
              </Field>
              {newDir !== agent.package_dir && (
                <Alert tone="warn">
                  <AlertDescription>
                    <span className="inline-flex items-center gap-1">
                      <s>{path(agent.package_dir)}</s>
                      <ArrowRight aria-hidden className="size-3" />
                      {path(newDir)}
                    </span>
                    <br />
                    {t('experiments.agentDialogs.packageDirChanged')}
                  </AlertDescription>
                </Alert>
              )}
              {takesEntryFile && (
                <Field>
                  <TipLabel htmlFor="edit-agent-entry-file" tip={t(ENTRY_FILE_HINT_KEY)}>
                    Entry File
                  </TipLabel>
                  <Input
                    id="edit-agent-entry-file"
                    value={entryFile}
                    placeholder={DEFAULT_ENTRY_FILE}
                    maxLength={200}
                    autoComplete="off"
                    onChange={(event) => setEntryFile(event.target.value)}
                  />
                </Field>
              )}
            </>
          )}
          <LabelsField id="edit-agent-labels" labels={labels} onChange={setLabels} />
          <DescriptionField
            id="edit-agent-description"
            value={description}
            onChange={setDescription}
          />
          {update.error && (
            <Alert tone="crit">
              <AlertDescription>
                {t('experiments.agentDialogs.saveFailed', { message: update.error.message })}
              </AlertDescription>
            </Alert>
          )}
        </DialogBody>
        {guard.asking ? (
          <DiscardFooter onKeep={guard.keepEditing} onDiscard={onClose} />
        ) : (
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={guard.requestClose}>
              Cancel
            </Button>
            <Button type="submit" form="edit-agent-form" disabled={!savable}>
              Save
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  )
}

/**
 * When no link is left, the server deletes the agent too (`drop_unused_agents`).
 * Runs exist only in linked Experiments, so without other links its runs are only in this one.
 */
export function RemoveAgentDialog({
  agent,
  experimentName,
  onClose,
  onRemoved,
}: {
  agent: Agent
  experimentName: string
  onClose: () => void
  onRemoved: () => void
}) {
  const { t } = useTranslation()
  const remove = useDeleteAgent(agent.experiment_id)
  const shared = useSharedAgents()
  const [forceAsked, setForceAsked] = useState(false)
  const runs = agent.run_count
  const willArchive = runs > 0 && agent.archived_at === null
  const forcing = forceAsked || (runs > 0 && agent.archived_at !== null)
  const refused = remove.error instanceof ApiError && remove.error.status === 409
  const danger = forcing || !willArchive
  const links = shared.data?.find((a) => a.id === agent.id)?.links
  const others = (links ?? []).filter((l) => l.experiment_id !== agent.experiment_id).length
  const orphan = links !== undefined && others === 0
  const keep = others ? t('experiments.agentDialogs.removeKeep', { count: others }) : ''

  let title = t('experiments.agentDialogs.removeTitle')
  let body = orphan
    ? t('experiments.agentDialogs.removeOrphan')
    : t('experiments.agentDialogs.removeUnlink', { keep })
  let action = 'Remove'
  if (forcing) {
    title = t('experiments.agentDialogs.forceTitle')
    body = t('experiments.agentDialogs.forceBody', {
      experiment: experimentName,
      count: runs,
      rest: orphan ? t('experiments.agentDialogs.forceOrphan') : keep,
    })
    action = `Delete ${runs} runs`
  } else if (willArchive) {
    title = t('experiments.agentDialogs.archiveTitle')
    body = t('experiments.agentDialogs.archiveBody', {
      experiment: experimentName,
      count: runs,
      keep,
    })
    action = 'Archive'
  }

  const go = () =>
    remove.mutate(
      { id: agent.id, force: forcing },
      // Archiving keeps the link, so the detail stays; unlinking goes back to the experiment.
      { onSuccess: () => (danger ? onRemoved() : onClose()) },
    )

  return (
    <Dialog open onOpenChange={(next) => !next && !remove.isPending && onClose()}>
      <DialogContent className="grid gap-4 p-5">
        <DialogHeader>
          <DialogTitle className="inline-flex items-center gap-2">
            <TriangleAlert
              aria-hidden
              className={cn('size-4', danger ? 'text-crit' : 'text-warn')}
            />
            {title}
          </DialogTitle>
          <DialogDescription>
            <b className="font-semibold text-foreground">{agent.name}</b>. {body}
          </DialogDescription>
        </DialogHeader>
        {shared.isError && (
          <Alert tone="crit">
            <AlertDescription>
              {t('experiments.agentDialogs.listFailed', { message: shared.error.message })}
            </AlertDescription>
          </Alert>
        )}
        {remove.error && (
          <Alert tone="crit">
            <AlertDescription>{refused ? UNFINISHED_RUNS : remove.error.message}</AlertDescription>
          </Alert>
        )}
        <DialogFooter>
          {!forcing && willArchive && (
            <Button
              variant="link"
              className="mr-auto text-crit"
              onClick={() => {
                remove.reset()
                setForceAsked(true)
              }}
            >
              Delete with runs
            </Button>
          )}
          <Button variant="secondary" disabled={remove.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant={danger ? 'danger' : 'warning'}
            disabled={remove.isPending || shared.data === undefined}
            onClick={go}
          >
            {action}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
