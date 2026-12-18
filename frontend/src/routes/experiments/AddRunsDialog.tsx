import { useQueries } from '@tanstack/react-query'
import { Settings, TriangleAlert, X } from 'lucide-react'
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from 'react'
import { Trans, useTranslation } from 'react-i18next'

import { api, ApiError, errorText, hasErrorText } from '@/api/client'
import {
  runtimeOf,
  useAgentCommitLists,
  useAgents,
  useOptionDrops,
  useRuntimes,
  type Agent,
  type Commit,
  type Runtime,
} from '@/api/queries/agents'
import { useApiKeys } from '@/api/queries/apiKeys'
import { type LlmModel } from '@/api/queries/catalog'
import type { Experiment } from '@/api/queries/experiments'
import {
  useRun,
  useRunCapacity,
  useRuns,
  useStartRunBatch,
  type RunBatchResult,
  type RunBatchStart,
  type RunDetail,
  type RunSummary,
} from '@/api/queries/runs'
import { useTaskSets } from '@/api/queries/taskSets'
import { ChipsInput } from '@/components/ChipsInput'
import { InfoTip, TipLabel } from '@/components/InfoTip'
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
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusPill } from '@/components/ui/status-pill'
import { Tag } from '@/components/ui/tag'
import i18n from '@/i18n'
import { cn } from '@/lib/utils'
import {
  AgentOptionsPopover,
  MAX_OPTIONS_ENV_LENGTH,
  optionsFor,
  optionValuesOf,
  type AgentOptions,
  type OptionField,
} from '@/routes/experiments/AgentOptionsPopover'
import { DialogBody } from '@/routes/experiments/DialogBody'
import { DiscardFooter } from '@/routes/experiments/DiscardFooter'
import { MissingKeyDialog } from '@/routes/experiments/MissingKeyDialog'
import { PickPanel } from '@/routes/experiments/PickPanel'
import { modelShortOf, plural, variantLabelOf } from '@/routes/experiments/stats'
import { useDiscardGuard } from '@/routes/experiments/useDiscardGuard'
import {
  agentOptionsText,
  harnessSelectionParts,
  MAX_TAG_LENGTH,
  MAX_TAGS,
  normalizeTag,
  priceOf,
  tagTooLong,
} from '@/routes/runs/format'

/** MAX_REPEATS in models/run.py: limit on runs started at once (agent × model × repeat). */
const MAX_EXECUTIONS = 10
/** MAX_CONCURRENT_TRIALS in models/run.py. */
const MAX_CONCURRENT_TRIALS = 16
const DEFAULT_CONCURRENT_TRIALS = 4
/** Model picked by default when there is an openrouter key. */
const DEFAULT_MODEL = 'openrouter/openai/gpt-oss-120b'
/** Column width of RunBatchStart.group_name in models/run.py. */
const GROUP_NAME_LIMIT = 200

/** Special version choice; commit shas and version numbers never contain parentheses. */
const OLDER = '(older)'
const ENTER = '(enter)'
const DEFAULT_LOG_LEVEL = 'default'

const LOG_LEVELS = [
  { value: DEFAULT_LOG_LEVEL, label: 'Default' },
  { value: 'info', label: 'Info' },
  { value: 'debug', label: 'Debug' },
]

/**
 * Version choice of one picked agent; an empty `choice` means untouched, so the default applies.
 */
type VersionPick = {
  /** A commit sha, version number, OLDER or ENTER. */
  choice: string
  older: string
  typed: string
  /** `typed` when the field was left; option fields recheck against it, not while typing. */
  settled: string
}

/** Text typed in run option fields: agent id → field key → text. Empty text means not chosen. */
type OptionTexts = Record<string, Record<string, string>>

/** Source of an Add runs opened by Duplicate; `repeats` is the source Run's repeat count. */
type Origin = { run: RunDetail; repeats: number }

/** Version of one picked agent; not settled yet while `missing` is non-null. */
type Resolved = {
  agent: Agent
  /**
   * Choice value; a typed version is ENTER plus the number settled when the field was left.
   * A change rechecks option fields.
   */
  choice: string
  commitSha: string | null
  version: string | null
  label: string
  missing: 'typed' | 'loading' | 'failed' | 'empty' | null
  agentSdk: boolean
}

/**
 * Version, options and Log level of one picked
 * agent, read by its row, the summary and the submit.
 */
type Chosen = Resolved & {
  runtime: Runtime | undefined
  /** Whether to draw the gear; only for runtimes and agent SDKs that take options. */
  configurable: boolean
  fields: OptionField[]
  unchecked: string | null
  ready: boolean
  empty: { text: string; crit?: boolean }
  texts: Record<string, string>
  errors: Record<string, string>
  payload: AgentOptions | null
  bad: 'field' | 'size' | null
  level: string
  /** Field key → models (short names) to which LiteLLM may not send that value. */
  litellm: Record<string, string[]>
  count: number
  summary: string
}

/**
 * Run record options as field text; nested SDK agent options
 * become `run.<name>` and `extensions.<id>.<name>` keys.
 */
function textsOf(options: Record<string, unknown>): Record<string, string> {
  const nested = Object.values(options).some((value) => typeof value === 'object')
  if (!nested) return Object.fromEntries(Object.entries(options).map(([k, v]) => [k, String(v)]))
  const run = (options.run ?? {}) as Record<string, unknown>
  const extensions = (options.extensions ?? {}) as Record<string, Record<string, unknown>>
  return Object.fromEntries([
    ...Object.entries(run).map(([name, value]) => [`run.${name}`, String(value)]),
    ...Object.entries(extensions).flatMap(([id, values]) =>
      Object.entries(values).map(([name, value]) => [`extensions.${id}.${name}`, String(value)]),
    ),
  ])
}

type Outcome = { batch: RunBatchResult | null; combos: number; error: string | null }

/** 0 or empty counts as 1. */
function countOf(text: string) {
  const n = Math.floor(Number(text))
  return Number.isFinite(n) && n >= 1 ? n : 1
}

/** Rejection text for a deployment with no run settings (`not_configured`). Add repeat on the Run screen uses the same sentence. */
export const NOT_CONFIGURED_REASON_KEY = 'common.runRefusal.notConfigured'

/**
 * Screen text for a server rejection, chosen by code
 * and status because server messages are in English.
 */
function reasonOf(code: string | undefined, status: number | undefined, message: string) {
  if (code === 'not_configured') return i18n.t(NOT_CONFIGURED_REASON_KEY)
  if (code === 'endpoint_not_openai_compatible')
    return i18n.t('experiments.addRuns.endpointNotOpenAi')
  // model_host_missing is the same fix as key_endpoint_missing.
  if (code === 'key_endpoint_missing' || code === 'model_host_missing')
    return i18n.t('experiments.addRuns.keyEndpointMissing')
  if (code === 'model_host_trailing_dot') return i18n.t('experiments.addRuns.modelHostTrailingDot')
  if (code === 'model_host_not_openable') return i18n.t('experiments.addRuns.modelHostNotOpenable')
  if (code === 'over_capacity') return i18n.t('experiments.addRuns.overCapacity')
  // A code with its own text in the language files names the real reason, so it wins over the
  // per-status sentences below.
  if (code !== undefined && hasErrorText(code)) return errorText(code, message)
  if (status === 422) return i18n.t('experiments.addRuns.refused')
  if (status === 409) return i18n.t('experiments.addRuns.duplicate')
  if (status === 502) return i18n.t('experiments.addRuns.unreachable')
  return message
}

function refusalOf(error: Error) {
  return error instanceof ApiError
    ? reasonOf(error.code, error.status, error.message)
    : error.message
}

/**
 * Add runs. Each combination of picked agent version and model is one Run with Repeats runs.
 * Opened from Duplicate (`fromRunId`), an agent detail (`agentId`) or Datasets (`taskSetId`).
 */
export function AddRunsDialog({
  experiment,
  fromRunId,
  agentId,
  taskSetId,
  onClose,
  onStarted,
  onAddAgent,
}: {
  experiment: Experiment
  fromRunId?: string
  agentId?: string
  taskSetId?: string
  onClose: () => void
  /** Runs started, if any; Overview's notice row uses them. */
  onStarted: (runs: RunSummary[]) => void
  onAddAgent: () => void
}) {
  const props = { experiment, onClose, onStarted, onAddAgent }
  return fromRunId ? (
    <PrefilledAddRuns runId={fromRunId} {...props} />
  ) : (
    <AddRunsForm origin={null} agentId={agentId} taskSetId={taskSetId} {...props} />
  )
}

/**
 * Load the source Run first and pass it as the form's
 * initial values; an empty form if it cannot be read.
 */
function PrefilledAddRuns({
  runId,
  ...props
}: {
  runId: string
  experiment: Experiment
  onClose: () => void
  onStarted: (runs: RunSummary[]) => void
  onAddAgent: () => void
}) {
  const { t } = useTranslation()
  const { data: run, isPending } = useRun(runId, { poll: false })
  const { data: runs, isPending: runsPending } = useRuns()
  if (isPending || runsPending)
    return (
      <Dialog open onOpenChange={(next) => !next && props.onClose()}>
        <DialogContent className="w-[min(40rem,calc(100vw-2rem))] p-5">
          <DialogHeader>
            <DialogTitle>Add runs</DialogTitle>
            <DialogDescription>{t('experiments.addRuns.loadingSource')}</DialogDescription>
          </DialogHeader>
          <Skeleton className="mt-4 h-64" />
        </DialogContent>
      </Dialog>
    )
  // A fork carries the original run's variant_id but is
  // not a repeat (`useVariantRuns` in `runs/variant.ts`).
  const repeats = run
    ? (runs ?? []).filter((r) => r.variant_id === run.variant_id && r.kind === 'benchmark').length
    : 1
  return <AddRunsForm origin={run ? { run, repeats: Math.max(1, repeats) } : null} {...props} />
}

/** Text in place of a list that was not received, instead of calling it empty. */
function unfetchedOf(list: string, error: Error | null) {
  return error
    ? i18n.t('experiments.addRuns.listFailed', { list, message: error.message })
    : i18n.t('experiments.addRuns.listLoading', { list })
}

/**
 * Models available for each provider with a registered
 * key; shares the cache of `useModels` in `catalog.ts`.
 */
function useKeyedModels(providers: string[]) {
  return useQueries({
    queries: providers.map((provider) => ({
      queryKey: ['models', provider],
      queryFn: async (): Promise<LlmModel[]> => {
        const { data } = await api.GET('/api/models', { params: { query: { provider } } })
        return data ?? []
      },
    })),
    combine: (results) =>
      results.flatMap((result, i) =>
        (result.data ?? []).map((model) => ({
          value: `${providers[i]}/${model.id}`,
          provider: providers[i],
          model,
        })),
      ),
  })
}

function AddRunsForm({
  experiment,
  origin,
  agentId,
  taskSetId: presetTaskSet,
  onClose,
  onStarted,
  onAddAgent,
}: {
  experiment: Experiment
  origin: Origin | null
  agentId?: string
  taskSetId?: string
  onClose: () => void
  onStarted: (runs: RunSummary[]) => void
  onAddAgent: () => void
}) {
  const { t } = useTranslation()
  const { data: agentList, error: agentsError } = useAgents(false, experiment.id)
  const { data: runtimes } = useRuntimes()
  const { data: keys } = useApiKeys()
  const { data: taskSets, error: taskSetsError } = useTaskSets()
  const { data: allRuns, error: runsError } = useRuns()
  const capacity = useRunCapacity().data
  const start = useStartRunBatch()

  const source = origin?.run ?? null
  const agents = useMemo(
    () => [...(agentList ?? [])].sort((a, b) => a.created_at.localeCompare(b.created_at)),
    [agentList],
  )
  const providers = useMemo(() => (keys ?? []).map((key) => key.provider), [keys])
  const keyed = useKeyedModels(providers)
  // Newest first; version candidates and the taskset default come from here.
  const experimentRuns = useMemo(
    () =>
      (allRuns ?? [])
        .filter((run) => run.experiment_id === experiment.id)
        .sort((a, b) => b.created_at.localeCompare(a.created_at)),
    [allRuns, experiment.id],
  )

  // Duplicate fills in the source agent's options
  // and Log level; other agents have other runtimes.
  const [initialOptions] = useState<OptionTexts>(() =>
    source?.agent_id && source.agent_options
      ? { [source.agent_id]: textsOf(source.agent_options) }
      : {},
  )
  const [initialLevels] = useState<Record<string, string>>(() =>
    source?.agent_id && source.agent_log_level ? { [source.agent_id]: source.agent_log_level } : {},
  )
  /** Row order of the picked agents; null means untouched, so the default applies. */
  const [order, setOrder] = useState<string[] | null>(null)
  const [picks, setPicks] = useState<Record<string, VersionPick>>({})
  const [models, setModels] = useState<string[] | null>(source ? [source.model] : null)
  const [taskSet, setTaskSet] = useState(presetTaskSet ?? '')
  const [repeats, setRepeats] = useState(String(origin?.repeats ?? 1))
  const [trials, setTrials] = useState(
    String(source?.n_concurrent_trials ?? DEFAULT_CONCURRENT_TRIALS),
  )
  const [optionTexts, setOptionTexts] = useState(initialOptions)
  const [logLevels, setLogLevels] = useState(initialLevels)
  const [timeoutText, setTimeoutText] = useState<string | null>(null)
  const [tags, setTags] = useState<string[] | null>(null)
  const [tagDraft, setTagDraft] = useState('')
  const [keyNoticeClosed, setKeyNoticeClosed] = useState(false)
  const [outcome, setOutcome] = useState<Outcome | null>(null)

  // ---- agents and versions ----
  const defaultOrder = source?.agent_id
    ? [source.agent_id]
    : agentId
      ? [agentId]
      : agents[0]
        ? [agents[0].id]
        : []
  const chosenAgents = (order ?? defaultOrder)
    .map((id) => agents.find((agent) => agent.id === id))
    .filter((agent): agent is Agent => agent !== undefined)
  const pickOf = (agent: Agent): VersionPick =>
    picks[agent.id] ?? { choice: '', older: '', typed: '', settled: '' }
  const setPick = (agent: Agent, patch: Partial<VersionPick>) =>
    setPicks((current) => ({ ...current, [agent.id]: { ...pickOf(agent), ...patch } }))

  const repoAgents = agents.filter((agent) => runtimeOf(runtimes, agent.runtime)?.requires_repo)
  const commitLists = useAgentCommitLists(
    repoAgents.map((agent) => ({
      experimentId: agent.experiment_id,
      agentId: agent.id,
      // Ask for the source commit even when it is outside
      // the recent list, so it can be picked again.
      include: source?.agent_id === agent.id ? (source.agent_git_sha ?? '') : '',
    })),
  )
  const olderAgents = repoAgents.filter((agent) => pickOf(agent).choice === OLDER)
  const olderLists = useAgentCommitLists(
    olderAgents.map((agent) => ({
      experimentId: agent.experiment_id,
      agentId: agent.id,
      page: 2,
    })),
  )
  const commitsOf = (agent: Agent) => commitLists[repoAgents.indexOf(agent)]
  const olderOf = (agent: Agent) => olderLists[olderAgents.indexOf(agent)]
  const versionsUsed = (agent: Agent) => [
    ...new Set(
      experimentRuns
        .filter((run) => run.agent_id === agent.id && run.agent_ref)
        .map((run) => run.agent_ref),
    ),
  ]

  /**
   * Version of an untouched agent: the source Run's commit, or else the latest.
   * The version number is the source's, the last used here, the last checked, or typed.
   */
  const defaultChoice = (agent: Agent, commits: Commit[] | undefined) => {
    const runtime = runtimeOf(runtimes, agent.runtime)
    if (runtime?.requires_repo) {
      const wanted = source?.agent_id === agent.id ? source.agent_git_sha : null
      if (wanted && commits?.some((commit) => commit.sha === wanted)) return wanted
      return commits?.[0]?.sha ?? ''
    }
    if (runtime?.takes_version) {
      if (source?.agent_id === agent.id && source.agent_ref) return source.agent_ref
      return versionsUsed(agent)[0] ?? runtime.options_checked_version ?? ENTER
    }
    return ''
  }

  const resolve = (agent: Agent): Resolved => {
    const runtime = runtimeOf(runtimes, agent.runtime)
    const pick = pickOf(agent)
    const agentSdk = runtime?.takes_log_level ?? false
    if (runtime?.requires_repo) {
      const list = commitsOf(agent)
      const choice = pick.choice || defaultChoice(agent, list?.data)
      if (choice === OLDER) {
        const older = olderOf(agent)
        const sha = pick.older || older?.data?.[0]?.sha || ''
        return {
          agent,
          choice: sha,
          commitSha: sha || null,
          version: null,
          label: sha.slice(0, 7) || '?',
          // A branch whose commits fit on one page gets an empty array for the next page.
          missing: sha ? null : older?.isError ? 'failed' : older?.isSuccess ? 'empty' : 'loading',
          agentSdk,
        }
      }
      return {
        agent,
        choice,
        commitSha: choice || null,
        version: null,
        label: choice.slice(0, 7) || '?',
        missing: choice ? null : list?.isError ? 'failed' : 'loading',
        agentSdk,
      }
    }
    if (runtime?.takes_version) {
      const choice = pick.choice || defaultChoice(agent, undefined)
      const version = choice === ENTER ? pick.typed.trim() : choice
      return {
        agent,
        choice: choice === ENTER ? `${ENTER}${pick.settled.trim()}` : choice,
        commitSha: null,
        version: version || null,
        label: version || '?',
        missing: version ? null : 'typed',
        agentSdk,
      }
    }
    return { agent, choice: '', commitSha: null, version: null, label: '', missing: null, agentSdk }
  }

  // ---- models, taskset, counts ----
  const chosenModels = models ?? (providers.includes('openrouter') ? [DEFAULT_MODEL] : [])
  const lastTaskSet =
    source?.task_set_id ?? experimentRuns.find((run) => run.task_set_id)?.task_set_id ?? ''
  // Only public tasksets can be picked, but the one this experiment used last stays the default
  // even when it is hidden or archived.
  const offered = (taskSets ?? []).filter((set) => set.published || set.id === lastTaskSet)
  const taskSetId =
    (taskSet && offered.some((set) => set.id === taskSet) && taskSet) ||
    offered.find((set) => set.id === lastTaskSet)?.id ||
    offered[0]?.id ||
    ''

  // ---- options ----
  const resolved = chosenAgents.map(resolve)
  const withOptions = resolved.map((r) => {
    const runtime = runtimeOf(runtimes, r.agent.runtime)
    const { fields, unchecked } = optionsFor(runtime, r.version)
    const texts = optionTexts[r.agent.id] ?? {}
    return { ...r, runtime, fields, unchecked, texts, ...optionValuesOf(fields, texts) }
  })
  // When an option that goes through LiteLLM has a value,
  // ask whether the picked model drops it; it only warns.
  const litellmAsked = withOptions.map((r) =>
    Object.fromEntries(
      r.fields
        .filter((field) => field.viaLitellm && field.key in r.values)
        .map((field) => [field.key, r.values[field.key]]),
    ),
  )
  // Ask with the value after typing pauses, not on every keystroke.
  const askedSettled = useSettled(
    Object.fromEntries(withOptions.map((r, i) => [r.agent.id, litellmAsked[i]])),
    DROPS_ASK_DELAY_MS,
  )
  const drops = useOptionDrops(
    withOptions.map((r) => ({
      runtime: r.agent.runtime,
      models: chosenModels,
      agentOptions: askedSettled[r.agent.id] ?? {},
    })),
  )
  const chosen: Chosen[] = withOptions.map((r, i) => {
    const level = logLevels[r.agent.id] ?? DEFAULT_LOG_LEVEL
    const bad =
      Object.keys(r.errors).length > 0
        ? 'field'
        : r.agentSdk && r.payload && JSON.stringify(r.payload).length > MAX_OPTIONS_ENV_LENGTH
          ? 'size'
          : null
    const dropped = drops[i]?.data ?? {}
    const litellm = Object.fromEntries(
      Object.keys(litellmAsked[i])
        .map((key) => [
          key,
          chosenModels.filter((model) => dropped[model]?.includes(key)).map(modelShortOf),
        ])
        .filter(([, names]) => names.length > 0),
    ) as Record<string, string[]>
    const parts = [
      r.payload ? agentOptionsText(r.payload) : '',
      r.agentSdk && level !== DEFAULT_LOG_LEVEL ? `log ${level}` : '',
    ].filter(Boolean)
    return {
      ...r,
      configurable: r.agentSdk || (r.runtime?.options.length ?? 0) > 0,
      ready: r.runtime !== undefined,
      empty: r.agentSdk
        ? { text: t('experiments.addRuns.noOptionsCommit') }
        : { text: t('experiments.addRuns.noOptionsVersion') },
      bad,
      level,
      litellm,
      count: Object.keys(r.values).length + (r.agentSdk && level !== DEFAULT_LOG_LEVEL ? 1 : 0),
      summary: bad
        ? t('experiments.addRuns.summaryBad')
        : parts.join(' / ') || t('experiments.addRuns.summaryDefault'),
    }
  })
  const setOption = (agent: Agent, key: string, text: string) =>
    setOptionTexts((current) => ({ ...current, [agent.id]: { ...current[agent.id], [key]: text } }))
  const dropOptions = useCallback(
    (agentId: string, keys: string[]) =>
      setOptionTexts((current) => ({
        ...current,
        [agentId]: Object.fromEntries(
          Object.entries(current[agentId] ?? {}).filter(([key]) => !keys.includes(key)),
        ),
      })),
    [],
  )

  const nAgents = chosen.length
  const nModels = chosenModels.length
  const reps = countOf(repeats)
  const trialCount = countOf(trials)
  const runs = nAgents * nModels
  const executions = runs * reps
  // Each run takes its trial slots plus one runner slot, as `_launch` in `services/runs.py` counts.
  const slots = executions * (trialCount + 1)
  const available = capacity?.available
  // Largest Concurrent trials that fits; the field
  // starts at 1, so below that the run count must drop.
  const fittingTrials = available === undefined ? 0 : Math.floor(available / executions) - 1
  const timeoutValue = Number(timeoutText ?? String(source?.timeout_multiplier ?? 1))
  const timeoutValid =
    timeoutText?.trim() !== '' && Number.isFinite(timeoutValue) && timeoutValue > 0
  const pending = chosen.find(
    (r) => r.missing === 'loading' || r.missing === 'failed' || r.missing === 'empty',
  )
  const invalidOptions = chosen.find((r) => r.bad)

  // Only the first reason, in policy order, is shown.
  const ruleWhy = !nAgents
    ? t('experiments.addRuns.ruleAgent')
    : !nModels
      ? t('experiments.addRuns.ruleModel')
      : chosen.some((r) => r.missing === 'typed')
        ? t('experiments.addRuns.ruleTyped')
        : invalidOptions
          ? invalidOptions.bad === 'size'
            ? t('experiments.addRuns.ruleOptionsSize', {
                agent: invalidOptions.agent.name,
                max: MAX_OPTIONS_ENV_LENGTH,
              })
            : t('experiments.addRuns.ruleOptionsBad', { agent: invalidOptions.agent.name })
          : pending
            ? pending.missing === 'failed'
              ? t('experiments.addRuns.ruleCommitsFailed', { agent: pending.agent.name })
              : pending.missing === 'empty'
                ? t('experiments.addRuns.ruleNoOlder', { agent: pending.agent.name })
                : t('experiments.addRuns.ruleCommitsLoading', { agent: pending.agent.name })
            : !timeoutValid
              ? t('experiments.addRuns.ruleTimeout')
              : trialCount > MAX_CONCURRENT_TRIALS
                ? t('experiments.addRuns.ruleTrials', {
                    max: MAX_CONCURRENT_TRIALS,
                    now: trialCount,
                  })
                : executions > MAX_EXECUTIONS
                  ? t('experiments.addRuns.ruleExecutions', {
                      max: MAX_EXECUTIONS,
                      now: executions,
                    })
                  : available !== undefined && slots > available
                    ? fittingTrials >= 1
                      ? t('experiments.addRuns.ruleCapacityTrials', {
                          available,
                          trials: fittingTrials,
                        })
                      : t('experiments.addRuns.ruleCapacity', { available })
                    : !taskSetId
                      ? t('experiments.addRuns.ruleNoTaskSet')
                      : ''

  // A list not received is not treated as empty. Until it arrives, Start is blocked before the rules below.
  const unfetched = [
    agentList === undefined && unfetchedOf('agent', agentsError),
    taskSets === undefined && unfetchedOf('taskset', taskSetsError),
    // The experiment's last taskset and version come from the Run list. Do not start with defaults before it arrives.
    allRuns === undefined && unfetchedOf('Run', runsError),
  ].filter(Boolean)
  const why = unfetched.length ? unfetched.join(' ') : ruleWhy

  const tagList = tags ?? source?.tags ?? []

  const dirty =
    order !== null ||
    Object.keys(picks).length > 0 ||
    models !== null ||
    taskSet !== '' ||
    repeats !== String(origin?.repeats ?? 1) ||
    trials !== String(source?.n_concurrent_trials ?? DEFAULT_CONCURRENT_TRIALS) ||
    logLevels !== initialLevels ||
    optionTexts !== initialOptions ||
    timeoutText !== null ||
    tags !== null ||
    tagDraft !== ''
  const guard = useDiscardGuard(dirty && outcome === null, onClose)

  const finish = (result: Outcome) => {
    const started = result.batch?.runs ?? []
    if (started.length > 0) onStarted(started)
    else onClose()
  }

  const submit = (event?: FormEvent) => {
    event?.preventDefault()
    if (why || start.isPending || tagTooLong(tagDraft)) return
    // One agent goes in the outer fields, several go per `agents` item.
    // The server rejects outer `harness_selection` and `agent_log_level` sent with `agents` (422).
    const axisOf = (r: Chosen) => ({
      ...(r.commitSha ? { commit_sha: r.commitSha } : {}),
      ...(r.version ? { agent_version: r.version } : {}),
      ...(r.payload ? { agent_options: r.payload } : {}),
      ...(r.agentSdk && r.level !== DEFAULT_LOG_LEVEL
        ? { agent_log_level: r.level as 'info' | 'debug' }
        : {}),
    })
    const agentAxis: Partial<RunBatchStart> =
      chosen.length === 1
        ? { agent_id: chosen[0].agent.id, ...axisOf(chosen[0]) }
        : { agents: chosen.map((r) => ({ agent_id: r.agent.id, ...axisOf(r) })) }
    const payload = {
      experiment_id: experiment.id,
      ...agentAxis,
      ...(chosenModels.length === 1 ? { model: chosenModels[0] } : { models: chosenModels }),
      task_set_id: taskSetId,
      repeats: reps,
      // The server needs a group name when more than one
      // run starts; there is no field for it on screen.
      ...(executions > 1 ? { group_name: experiment.name.slice(0, GROUP_NAME_LIMIT) } : {}),
      n_concurrent_trials: trialCount,
      timeout_multiplier: timeoutValue,
      tags: tagList,
    } as RunBatchStart
    start.mutate(payload, {
      onSuccess: (batch) => {
        if (batch.failed === null) finish({ batch, combos: runs, error: null })
        else setOutcome({ batch, combos: runs, error: null })
      },
      onError: (error) => setOutcome({ batch: null, combos: runs, error: refusalOf(error) }),
    })
  }

  if (outcome)
    return (
      <Dialog open onOpenChange={(next) => !next && finish(outcome)}>
        <DialogContent className="flex max-h-[calc(100dvh-2rem)] w-[min(40rem,calc(100vw-2rem))] flex-col gap-4 p-5">
          <ResultView outcome={outcome} agents={agents} />
          <DialogFooter>
            <Button onClick={() => finish(outcome)}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    )

  const byModel = new Map(keyed.map((o) => [o.value, o]))
  return (
    <>
      <Dialog open onOpenChange={(next) => !next && guard.requestClose()}>
        <DialogContent
          className="flex max-h-[calc(100dvh-2rem)] w-[min(40rem,calc(100vw-2rem))] flex-col gap-4 p-5"
          onOpenAutoFocus={(event) => {
            event.preventDefault()
            const field = (event.currentTarget as HTMLElement).querySelector<HTMLElement>(
              'button[role=combobox], input:not([type=hidden], [type=checkbox], [type=radio]), textarea',
            )
            field?.focus()
            if (field instanceof HTMLInputElement)
              field.setSelectionRange(field.value.length, field.value.length)
          }}
        >
          <DialogHeader>
            <DialogTitle>Add runs</DialogTitle>
            <DialogDescription>
              <b className="text-foreground">{experiment.name}</b>
              {experiment.description && ` · ${experiment.description}`}
            </DialogDescription>
          </DialogHeader>
          {/* minmax(0,1fr) stops long commit labels from pushing the body sideways. */}
          <DialogBody id="add-runs-form" onSubmit={submit} className="grid-cols-[minmax(0,1fr)]">
            {source && (
              <Alert tone="info">
                <AlertDescription>
                  <Trans
                    i18nKey="experiments.addRuns.copiedFrom"
                    values={{ run: variantLabelOf(source) }}
                    components={{ b: <b className="text-foreground" /> }}
                  />{' '}
                  {variantLabelOf(source)}
                </AlertDescription>
              </Alert>
            )}

            <div className="grid grid-cols-[minmax(0,1fr)] gap-2">
              <p className="text-[13px] font-medium">
                Agent · version
                <Count n={nAgents} />
              </p>
              {agentList === undefined ? (
                <p className="text-xs text-muted-foreground">{unfetchedOf('agent', agentsError)}</p>
              ) : agents.length === 0 ? (
                <p className="text-xs text-muted-foreground">
                  <Trans
                    i18nKey="experiments.addRuns.noAgents"
                    components={{
                      add: (
                        <Button type="button" variant="secondary" size="xs" onClick={onAddAgent} />
                      ),
                    }}
                  />
                </p>
              ) : (
                <>
                  {chosen.length > 0 && (
                    <div className="grid grid-cols-[minmax(0,1fr)] gap-1.5">
                      {chosen.map((r) => (
                        <AgentRow
                          key={r.agent.id}
                          chosen={r}
                          runtimeKind={
                            r.runtime?.requires_repo
                              ? 'repo'
                              : r.runtime?.takes_version
                                ? 'version'
                                : 'image'
                          }
                          pick={pickOf(r.agent)}
                          choice={
                            pickOf(r.agent).choice ||
                            defaultChoice(r.agent, commitsOf(r.agent)?.data)
                          }
                          commits={commitsOf(r.agent)?.data}
                          older={olderOf(r.agent)?.data}
                          versions={versionsUsed(r.agent)}
                          latest={r.runtime?.options_checked_version ?? null}
                          onChange={(patch) => setPick(r.agent, patch)}
                          onOption={(key, text) => setOption(r.agent, key, text)}
                          onDrop={dropOptions}
                          onLevel={(level) =>
                            setLogLevels((current) => ({ ...current, [r.agent.id]: level }))
                          }
                          onRemove={() =>
                            setOrder(
                              chosenAgents.map((a) => a.id).filter((id) => id !== r.agent.id),
                            )
                          }
                        />
                      ))}
                    </div>
                  )}
                  <PickPanel
                    noun="agents"
                    items={agents.map((agent) => ({
                      id: agent.id,
                      name: agent.name,
                      description: agent.runtime,
                    }))}
                    selected={chosenAgents.map((agent) => agent.id)}
                    onApply={setOrder}
                  />
                </>
              )}
            </div>

            <div className="grid grid-cols-[minmax(0,1fr)] gap-2">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <p className="text-[13px] font-medium">
                  Models
                  <Count n={chosenModels.length} />
                </p>
                <span className="text-xs text-muted-foreground">
                  {t('experiments.addRuns.modelsNote')}
                </span>
              </div>
              {chosenModels.length > 0 && (
                <div className="grid gap-1">
                  {chosenModels.map((value) => {
                    const option = byModel.get(value)
                    const provider = option?.provider ?? value.split('/')[0]
                    return (
                      <div
                        key={value}
                        className="flex items-center gap-2 rounded-md border px-2.5 py-1 text-[13px]"
                      >
                        <span title={value}>{modelShortOf(value)}</span>
                        <span className="ml-auto font-mono text-xs text-muted-foreground">
                          {provider} · {option ? priceOf(option.model) : '–'}
                        </span>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-xs"
                          aria-label={`Remove model ${modelShortOf(value)}`}
                          onClick={() => setModels(chosenModels.filter((v) => v !== value))}
                        >
                          <X />
                        </Button>
                      </div>
                    )
                  })}
                </div>
              )}
              <PickPanel
                noun="models"
                items={keyed
                  .map((o) => ({
                    id: o.value,
                    name: modelShortOf(o.model.id),
                    provider: o.provider,
                    description: `${o.provider} · ${priceOf(o.model)}`,
                  }))
                  // Grouped by provider, then by display name;
                  // numbers sort by size, so 5.10 comes after 5.9.
                  .sort(
                    (a, b) =>
                      a.provider.localeCompare(b.provider) ||
                      a.name.localeCompare(b.name, undefined, { numeric: true }),
                  )}
                selected={chosenModels}
                onApply={setModels}
                // A model not in the list can still be typed as
                // `provider/model` for a provider with a key.
                typed={(query) => {
                  const provider = query.split('/')[0]
                  return query.includes('/') && providers.includes(provider) && !query.endsWith('/')
                    ? query
                    : null
                }}
              />
            </div>

            <div className="grid grid-cols-[minmax(0,1fr)_120px_140px] gap-3">
              <Field>
                <FieldLabel htmlFor="add-runs-taskset">Taskset</FieldLabel>
                <Select value={taskSetId} onValueChange={(value) => value && setTaskSet(value)}>
                  <SelectTrigger id="add-runs-taskset" aria-label="Taskset">
                    <SelectValue
                      placeholder={
                        taskSets === undefined
                          ? unfetchedOf('taskset', taskSetsError)
                          : t('experiments.addRuns.noTaskSets')
                      }
                    />
                  </SelectTrigger>
                  <SelectContent>
                    {offered.map((set) => (
                      <SelectItem key={set.id} value={set.id}>
                        {set.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field>
                <FieldLabel htmlFor="add-runs-repeats">Repeats</FieldLabel>
                <Input
                  id="add-runs-repeats"
                  type="number"
                  min={1}
                  max={MAX_EXECUTIONS}
                  value={repeats}
                  onChange={(event) => setRepeats(event.target.value)}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="add-runs-trials">Concurrent trials</FieldLabel>
                <Input
                  id="add-runs-trials"
                  type="number"
                  min={1}
                  max={MAX_CONCURRENT_TRIALS}
                  value={trials}
                  onChange={(event) => setTrials(event.target.value)}
                />
              </Field>
            </div>

            <Summary
              chosen={chosen}
              models={chosenModels}
              reps={reps}
              trials={trialCount}
              slots={slots}
              capacity={capacity}
              why={why}
            />

            <div className="grid grid-cols-[minmax(0,1fr)] gap-2">
              <p className="text-[13px] font-medium">Options</p>
              <div className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2">
                <span className="inline-flex min-w-0 items-center gap-1.5">
                  <label htmlFor="add-runs-timeout" className="text-[13px] font-semibold">
                    Timeout multiplier
                  </label>
                  <InfoTip text={t('experiments.addRuns.timeoutHint')} />
                </span>
                <Input
                  id="add-runs-timeout"
                  type="number"
                  min={0}
                  step="any"
                  className="w-[120px] flex-none"
                  value={timeoutText ?? String(source?.timeout_multiplier ?? 1)}
                  onChange={(event) => setTimeoutText(event.target.value)}
                />
              </div>
            </div>

            <Field>
              <TipLabel htmlFor="add-runs-tags" tip={t('experiments.addRuns.tagsHint')}>
                Tags
              </TipLabel>
              <ChipsInput
                id="add-runs-tags"
                label="Tags"
                values={tagList}
                draft={tagDraft}
                onDraftChange={setTagDraft}
                onAdd={() => {
                  if (tagTooLong(tagDraft)) return
                  const tag = normalizeTag(tagDraft)
                  setTagDraft('')
                  if (!tag || tagList.includes(tag) || tagList.length >= MAX_TAGS) return
                  setTags([...tagList, tag])
                }}
                onRemove={(tag) => setTags(tagList.filter((t) => t !== tag))}
                removeLabel={(tag) => `Remove tag ${tag}`}
                placeholder={tagList.length ? '' : 'baseline'}
                maxLength={MAX_TAG_LENGTH}
                color="gray"
                compact
              />
            </Field>
          </DialogBody>
          {guard.asking ? (
            <DiscardFooter onKeep={guard.keepEditing} onDiscard={onClose} />
          ) : (
            <DialogFooter>
              <p className="mr-auto self-center text-xs text-muted-foreground">
                {t('experiments.addRuns.footerNote')}
              </p>
              <Button type="button" variant="secondary" onClick={guard.requestClose}>
                Cancel
              </Button>
              <Button
                type="submit"
                form="add-runs-form"
                disabled={why !== '' || start.isPending || tagTooLong(tagDraft)}
              >
                Start
              </Button>
            </DialogFooter>
          )}
        </DialogContent>
      </Dialog>
      {keys !== undefined && keys.length === 0 && !keyNoticeClosed && (
        <MissingKeyDialog onClose={() => setKeyNoticeClosed(true)} />
      )}
    </>
  )
}

function Count({ n }: { n: number }) {
  return n > 0 ? (
    <span className="ml-1 text-xs font-normal text-muted-foreground">{n} selected</span>
  ) : null
}

/**
 * Select width: wide enough for the longest item,
 * capped at 320px. Korean counts wider than Latin text.
 */
function selectWidth(labels: string[]) {
  const width = (label: string) =>
    40 + [...label].reduce((sum, c) => sum + (/[\u1100-\uffff]/.test(c) ? 12 : 6.3), 0)
  return Math.min(320, Math.round(Math.max(120, ...labels.map(width))))
}

function AgentRow({
  chosen,
  runtimeKind,
  pick,
  choice,
  commits,
  older,
  versions,
  latest,
  onChange,
  onOption,
  onDrop,
  onLevel,
  onRemove,
}: {
  chosen: Chosen
  runtimeKind: 'repo' | 'version' | 'image'
  pick: VersionPick
  choice: string
  commits: Commit[] | undefined
  older: Commit[] | undefined
  versions: string[]
  /** Last version with checked options, marked `(latest)` in the list. */
  latest: string | null
  onChange: (patch: Partial<VersionPick>) => void
  onOption: (key: string, text: string) => void
  onDrop: (agentId: string, keys: string[]) => void
  onLevel: (level: string) => void
  onRemove: () => void
}) {
  const { t } = useTranslation()
  const { agent } = chosen
  const typedRef = useRef<HTMLInputElement>(null)
  // Choosing manual entry closes the Select; send
  // focus to the input instead of back to the trigger.
  const enterPicked = useRef(false)
  // The list is oldest first. The server appends a source
  // commit outside the recent list, so it ends up first.
  const used = [...versions].reverse().map((v) => ({
    value: v,
    label: v === latest ? `${v} (latest)` : v,
  }))
  const options =
    runtimeKind === 'repo'
      ? [
          ...[...(commits ?? [])].reverse().map((c) => ({
            value: c.sha,
            label: `${c.sha.slice(0, 7)} · ${c.message}`,
          })),
          { value: OLDER, label: 'Older commits…' },
        ]
      : runtimeKind === 'version'
        ? [
            ...(latest && !versions.includes(latest)
              ? [{ value: latest, label: `${latest} (latest)` }]
              : []),
            ...used,
            { value: ENTER, label: 'Enter version…' },
          ]
        : []
  const olderLabels = (older ?? []).map(
    (c) => `${c.sha.slice(0, 7)} · ${c.message} · ${c.committed_at.slice(5, 10).replace('-', '/')}`,
  )
  const drop = useCallback((keys: string[]) => onDrop(agent.id, keys), [onDrop, agent.id])
  return (
    <div className="flex items-center gap-2 rounded-md border px-2.5 py-1.5">
      <span className="text-[13px] whitespace-nowrap">
        <b>{agent.name}</b>{' '}
        <span className="font-mono text-xs text-muted-foreground">{agent.runtime}</span>
      </span>
      <div className="ml-auto flex min-w-0 flex-1 items-center justify-end gap-1.5">
        {options.length > 0 && (
          <span
            className="min-w-0"
            style={{ flex: `0 1 ${selectWidth(options.map((o) => o.label))}px` }}
          >
            <Select
              value={choice}
              onValueChange={(value) => {
                if (!value) return
                enterPicked.current = value === ENTER
                onChange({ choice: value })
              }}
              disabled={runtimeKind === 'repo' && commits === undefined}
            >
              <SelectTrigger size="sm" aria-label={`${agent.name} version`} className="w-full">
                <SelectValue placeholder={t('experiments.addRuns.commitsLoading')} />
              </SelectTrigger>
              <SelectContent
                onCloseAutoFocus={(event) => {
                  if (!enterPicked.current) return
                  enterPicked.current = false
                  event.preventDefault()
                  typedRef.current?.focus()
                }}
              >
                {options.map((o) => (
                  <SelectItem key={o.value} value={o.value}>
                    {o.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </span>
        )}
        {choice === OLDER && (
          <span className="min-w-0" style={{ flex: `0 1 ${selectWidth(olderLabels)}px` }}>
            <Select
              value={pick.older || older?.[0]?.sha || ''}
              onValueChange={(value) => value && onChange({ older: value })}
              disabled={!older?.length}
            >
              <SelectTrigger
                size="sm"
                aria-label={t('experiments.addRuns.olderLabel', { agent: agent.name })}
                className="w-full"
              >
                <SelectValue
                  placeholder={
                    older?.length === 0
                      ? t('experiments.addRuns.noOlder')
                      : t('experiments.addRuns.olderLoading')
                  }
                />
              </SelectTrigger>
              <SelectContent>
                {(older ?? []).map((c, i) => (
                  <SelectItem key={c.sha} value={c.sha}>
                    {olderLabels[i]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </span>
        )}
        {choice === ENTER && (
          <Input
            ref={typedRef}
            aria-label={t('experiments.addRuns.typedLabel', { agent: agent.name })}
            placeholder={versions[0] ?? latest ?? ''}
            maxLength={100}
            className="h-7 w-[110px] text-xs"
            value={pick.typed}
            onChange={(event) => onChange({ typed: event.target.value })}
            onBlur={() => onChange({ settled: pick.typed })}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing)
                onChange({ settled: pick.typed })
            }}
          />
        )}
        {chosen.configurable && (
          <AgentOptionsPopover
            agentName={agent.name}
            runtimeName={agent.runtime}
            version={chosen.label}
            fields={chosen.fields}
            unchecked={chosen.unchecked}
            checkedVersion={chosen.runtime?.options_checked_version ?? null}
            empty={chosen.empty}
            texts={chosen.texts}
            errors={chosen.errors}
            litellm={chosen.litellm}
            count={chosen.count}
            bad={chosen.bad !== null}
            summary={chosen.summary}
            basis={chosen.choice}
            ready={chosen.ready}
            onChange={onOption}
            onDrop={drop}
          >
            {chosen.agentSdk && (
              <>
                <div className="grid grid-cols-[minmax(0,9rem)_minmax(0,1fr)] items-center gap-x-3 border-t pt-2">
                  <span className="inline-flex items-center gap-1 text-xs font-semibold">
                    Log level
                    <InfoTip text={t('experiments.addRuns.logLevelHint')} />
                  </span>
                  <Select value={chosen.level} onValueChange={(value) => value && onLevel(value)}>
                    <SelectTrigger size="sm" aria-label={`${agent.name} log level`}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {LOG_LEVELS.map((l) => (
                        <SelectItem key={l.value} value={l.value}>
                          {l.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </>
            )}
          </AgentOptionsPopover>
        )}
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={`Remove ${agent.name}`}
          onClick={onRemove}
        >
          <X />
        </Button>
      </div>
    </div>
  )
}

/**
 * Formula, combinations, slots and blocking reason. One
 * row per agent; each model Tag in a row is one Run.
 */
function Summary({
  chosen,
  models,
  reps,
  trials,
  slots,
  capacity,
  why,
}: {
  chosen: Chosen[]
  models: string[]
  reps: number
  trials: number
  slots: number
  capacity: { limit: number; in_use: number; available: number } | undefined
  why: string
}) {
  const { t } = useTranslation()
  const runs = chosen.length * models.length
  const executions = runs * reps
  const token = (color: 'blue' | 'teal', n: number, unit: string, placeholder: string) =>
    n ? (
      <Tag color={color}>
        <b>{n}</b>&nbsp;{plural(n, unit)}
      </Tag>
    ) : (
      <Tag>{placeholder}</Tag>
    )
  const op = (text: ReactNode) => <span className="text-muted-foreground">{text}</span>
  return (
    <div
      aria-live="polite"
      className={cn(
        'min-w-0 rounded-md border px-3 py-2.5 text-xs',
        why && chosen.length > 0 && models.length > 0 && 'border-crit',
      )}
    >
      <div className="flex flex-wrap items-center gap-1.5">
        {token('blue', chosen.length, 'agent', 'agent ?')}
        {op(<X className="size-3" />)}
        {token('teal', models.length, 'model', 'model ?')}
        {op('=')}
        <Tag>
          <b>{runs}</b>&nbsp;runs
        </Tag>
        {op(<X className="size-3" />)}
        <Tag>
          <b>{reps}</b>&nbsp;repeats
        </Tag>
        {op('=')}
        <Tag>
          <b>{executions}</b>&nbsp;executions
        </Tag>
      </div>
      {chosen.length > 0 && models.length > 0 && (
        <div className="mt-2 grid grid-cols-[fit-content(40%)_minmax(0,1fr)_max-content] gap-x-2">
          {chosen.map((r) => {
            const name = `${r.agent.name}${r.label ? ` @ ${r.label}` : ''}`
            return (
              <div
                key={r.agent.id}
                className="col-span-full grid grid-cols-subgrid items-start border-t py-1.5"
              >
                <div className="grid min-w-0 gap-0.5">
                  <Tag color="blue" className="max-w-full" title={name}>
                    <span className="min-w-0 truncate">{name}</span>
                  </Tag>
                  {r.configurable && r.summary !== t('experiments.addRuns.summaryDefault') && (
                    <span
                      className={cn(
                        'min-w-0 truncate',
                        r.bad ? 'text-crit' : 'text-muted-foreground',
                      )}
                      title={r.summary}
                    >
                      <Settings className="mr-1 inline size-3 align-[-2px]" />
                      {r.summary}
                    </span>
                  )}
                  {Object.entries(r.litellm).map(([key, names]) => (
                    <span key={key} className="min-w-0 text-warn">
                      <TriangleAlert className="mr-1 inline size-3 align-[-2px]" />
                      {t('experiments.addRuns.litellmDrop', { names: names.join(', '), key })}
                    </span>
                  ))}
                </div>
                <div className="flex min-w-0 flex-1 flex-wrap gap-1">
                  {models.map((model) => (
                    <Tag
                      key={model}
                      color="teal"
                      title={t('experiments.addRuns.comboTitle', {
                        agent: r.agent.name,
                        model: modelShortOf(model),
                        count: reps,
                      })}
                    >
                      {modelShortOf(model)}
                    </Tag>
                  ))}
                </div>
                <span className="text-right leading-[22px] whitespace-nowrap text-muted-foreground">
                  {models.length} {plural(models.length, 'run')}
                </span>
              </div>
            )
          })}
        </div>
      )}
      {capacity && (
        <div className="mt-2 text-muted-foreground">
          {t('experiments.addRuns.capacity', {
            slots,
            available: capacity.available,
            limit: capacity.limit,
            inUse: capacity.in_use,
            trials,
          })}
        </div>
      )}
      {why && <div className="mt-1 font-medium text-crit">{why}</div>}
    </div>
  )
}

/** How long input must pause before asking for LiteLLM warnings. */
const DROPS_ASK_DELAY_MS = 400

/** A value unchanged for `ms`; the first value is not delayed. Values are compared as JSON. */
function useSettled<T>(value: T, ms: number): T {
  const key = JSON.stringify(value)
  const [settled, setSettled] = useState(key)
  useEffect(() => {
    const timer = setTimeout(() => setSettled(key), ms)
    return () => clearTimeout(timer)
  }, [key, ms])
  return useMemo(() => JSON.parse(settled) as T, [settled])
}

/**
 * Submission result: Runs started and where it stopped, or why the whole submission was rejected.
 */
function ResultView({ outcome, agents }: { outcome: Outcome; agents: Agent[] }) {
  const { t } = useTranslation()
  const started = outcome.batch?.runs ?? []
  const variants = [...new Map(started.map((run) => [run.variant_id, run])).values()]
  const repeatsOf = (variantId: string) =>
    started.filter((run) => run.variant_id === variantId).length
  const failed = outcome.batch?.failed ?? null
  const failedAgent = failed ? agents.find((agent) => agent.id === failed.agent_id) : undefined
  // Include options and Harness so batches of the same Agent
  // and version that differ only there are told apart.
  const failedChoices = failed
    ? [
        failed.agent_options ? agentOptionsText(failed.agent_options) : '',
        failed.harness_selection
          ? `harness ${harnessSelectionParts(failed.harness_selection).join('; ')}`
          : '',
      ].filter(Boolean)
    : []
  const failedAt = failed
    ? `${failedAgent?.name ?? '?'}${failed.commit_sha ? ` @ ${failed.commit_sha.slice(0, 7)}` : failed.agent_version ? ` @ ${failed.agent_version}` : ''}${failedChoices.length ? ` (${failedChoices.join(' · ')})` : ''} · ${modelShortOf(failed.model)}`
    : ''
  return (
    <>
      <DialogHeader>
        <DialogTitle>Add runs</DialogTitle>
        <DialogDescription>
          {t('experiments.addRuns.resultStarted', {
            count: outcome.combos,
            started: variants.length,
          })}
        </DialogDescription>
      </DialogHeader>
      <div className="grid gap-3">
        {variants.length > 0 && (
          <ul className="grid gap-1.5">
            {variants.map((run) => (
              <li
                key={run.variant_id}
                className="flex items-center justify-between gap-2 rounded-md border px-3 py-2"
              >
                <span>
                  <b>{variantLabelOf(run)}</b>{' '}
                  <span className="font-mono text-xs text-muted-foreground">
                    × {repeatsOf(run.variant_id)}
                  </span>
                </span>
                <StatusPill tone="warn">queued</StatusPill>
              </li>
            ))}
          </ul>
        )}
        <Alert tone="crit">
          <AlertDescription>
            {failed
              ? t('experiments.addRuns.resultStopped', {
                  at: failedAt,
                  reason: reasonOf(failed.code, undefined, failed.message),
                })
              : outcome.error}
          </AlertDescription>
        </Alert>
      </div>
    </>
  )
}
