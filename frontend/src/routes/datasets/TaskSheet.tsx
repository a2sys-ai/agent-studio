import { useQueries } from '@tanstack/react-query'
import { Globe, Lock, X } from 'lucide-react'
import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import type { Dataset, DatasetTask, SolveStat, TaskStats, TrialRef } from '@/api/queries/catalog'
import type { RunSummary } from '@/api/queries/runs'
import { useTaskDefinition } from '@/api/queries/tasks'
import { fetchTaskSet, TASK_SETS_KEY, type TaskSetSummary } from '@/api/queries/taskSets'
import { RouterTextLink } from '@/components/RouterTextLink'
import { Tooltip } from '@/components/Tooltip'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { Skeleton } from '@/components/ui/skeleton'
import { Tag } from '@/components/ui/tag'
import { Meter } from '@/routes/experiments/ExperimentBars'
import { pct, stampOf } from '@/routes/experiments/stats'
import { repeatPath } from '@/routes/runs/paths'
import {
  SOURCE_LABEL,
  envDuration,
  envGb,
  networkOf,
  rateOf,
  rateTone,
  runLabelOf,
  shortVersion,
  taskDuration,
  taskUsd,
  titleOf,
  unfetchedText,
} from '@/routes/datasets/format'
import { CategoryTag, DifficultyPill } from '@/routes/datasets/parts'
import {
  useOpenTrial,
  useTaskRuns,
  type RecentFilter,
  type TaskRun,
} from '@/routes/datasets/recentRuns'

const SHEET_MIN = 440
const SHEET_MAX = 960

/** 넓히기 전의 너비. class 의 440px(`xl` 이상 560px)과 같다. jsdom 에는 matchMedia 가 없다. */
function defaultSheetWidth(): number {
  return window.matchMedia?.('(min-width: 80rem)').matches ? 560 : 440
}

const TONE_FILL = { good: 'bg-good', warn: 'bg-warn', crit: 'bg-crit' } as const

const MARKS: Record<TaskRun['result'], { sign: string; label: string; className: string }> = {
  resolved: { sign: '✓', label: 'Resolved', className: 'text-good' },
  failed: { sign: '✗', label: 'Failed', className: 'text-crit' },
  stopped: { sign: '–', label: 'Stopped', className: 'text-muted-foreground' },
  running: { sign: '–', label: 'Running', className: 'text-muted-foreground' },
  not_graded: { sign: '–', label: 'Not graded', className: 'text-muted-foreground' },
}

/** 수정키 없는 왼쪽 클릭인가. 아니면 새 탭, 새 창 열기를 브라우저에 맡긴다. */
function isPlainClick(event: React.MouseEvent) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey
}

function Label({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <p className={`mt-4 mb-2 text-sm font-medium text-foreground ${className ?? ''}`}>{children}</p>
  )
}

/**
 * Task detail opening on the right without covering the list; ↑↓ open the adjacent visible task.
 * `paused` is set while another dialog is open and takes the keys.
 */
export function TaskSheet({
  dataset,
  task,
  stat,
  statsNote,
  runs,
  sets,
  setsFailed,
  order,
  paused,
  picked,
  onTogglePick,
  onOpen,
  onClose,
  onOpenTaskSet,
}: {
  dataset: Dataset
  task: DatasetTask
  stat: TaskStats | undefined
  /** Why the stats are missing, or an empty string once they arrived. */
  statsNote: string
  runs: RunSummary[]
  /** undefined means it was not received. */
  sets: TaskSetSummary[] | undefined
  setsFailed: boolean
  order: string[]
  paused: boolean
  picked?: boolean
  onTogglePick?: () => void
  onOpen: (name: string) => void
  onClose: () => void
  onOpenTaskSet: (id: string) => void
}) {
  const { t } = useTranslation()
  const definition = useTaskDefinition(dataset.name, dataset.version, task.name)
  const [filter, setFilter] = useState<RecentFilter>('all')
  const recent = useTaskRuns(dataset.name, dataset.version, task.name, filter)
  const openTrial = useOpenTrial()
  const details = useQueries({
    queries: (sets ?? []).map((set) => ({
      queryKey: [...TASK_SETS_KEY, set.id],
      queryFn: () => fetchTaskSet(set.id),
    })),
  })
  const including = (sets ?? []).filter((_, i) => details[i]?.data?.task_names.includes(task.name))
  // Saying no taskset contains this task needs the taskset list and every taskset's task list.
  const includingKnown = sets !== undefined && details.every((detail) => detail.data)
  const includingFailed = details.some((detail) => detail.isError)

  useEffect(() => {
    if (paused) return
    const onKey = (event: KeyboardEvent) => {
      if (event.isComposing) return
      if (event.key === 'Escape') {
        event.preventDefault()
        onClose()
        return
      }
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
      const target = event.target as HTMLElement | null
      if (target?.closest('input, textarea, select, [role="listbox"]')) return
      const i = order.indexOf(task.name)
      const next = order[i + (event.key === 'ArrowDown' ? 1 : -1)]
      if (i < 0 || !next) return
      event.preventDefault()
      onOpen(next)
      document
        .querySelector(`[data-task-row="${CSS.escape(next)}"]`)
        ?.scrollIntoView({ block: 'nearest' })
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [paused, order, task.name, onOpen, onClose])

  // 넓히기 전에는 null 이고 너비는 화면 폭에 따른 class 를 따른다. 페이지는 기본 너비만큼만
  // 비워 두므로 넓힌 패널은 목록 위에 겹친다.
  const [sheetWidth, setSheetWidth] = useState<number | null>(null)
  // 끄는 중에 Esc 로 닫혀도 글자 선택 막음과 손잡이 리스너를 푼다.
  const stopResize = useRef<() => void>(undefined)
  useEffect(() => () => stopResize.current?.(), [])
  // 스크롤바를 뺀 창 너비. 넓힌 너비의 CSS 상한 `100%` 와 같은 폭이다.
  const viewport = () => document.documentElement.clientWidth
  const maxWidth = () => Math.min(SHEET_MAX, viewport())
  // 창을 줄인 뒤에도 키 입력은 지금 그려진 너비에서 시작한다.
  const currentWidth = () => Math.min(sheetWidth ?? defaultSheetWidth(), maxWidth())
  const resize = (px: number) =>
    setSheetWidth(Math.round(Math.min(maxWidth(), Math.max(SHEET_MIN, px))))
  const startResize = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || stopResize.current) return
    event.preventDefault()
    const handle = event.currentTarget
    const pointer = event.pointerId
    handle.setPointerCapture(pointer)
    document.body.style.userSelect = 'none'
    const move = (moved: PointerEvent) => {
      if (moved.pointerId === pointer) resize(viewport() - moved.clientX)
    }
    const stop = () => {
      document.body.style.userSelect = ''
      handle.removeEventListener('pointermove', move)
      handle.removeEventListener('pointerup', up)
      handle.removeEventListener('pointercancel', up)
      stopResize.current = undefined
    }
    const up = (ended: PointerEvent) => {
      if (ended.pointerId === pointer) stop()
    }
    handle.addEventListener('pointermove', move)
    handle.addEventListener('pointerup', up)
    handle.addEventListener('pointercancel', up)
    stopResize.current = stop
  }
  const onResizeKey = (event: React.KeyboardEvent) => {
    const step = event.shiftKey ? 40 : 12
    if (event.key === 'ArrowLeft') resize(currentWidth() + step)
    else if (event.key === 'ArrowRight') resize(currentWidth() - step)
    else if (event.key === 'Home') setSheetWidth(null)
    else return
    event.preventDefault()
  }

  const rate = rateOf(stat)
  const network = networkOf(task.network_mode)
  const def = definition.data
  const repo = def?.git_url
    ? def.git_url.replace(/^https:\/\/github\.com\//, '').replace(/\.git$/, '')
    : ''
  const github = def?.git_url
    ? `https://github.com/${repo}/tree/${def.git_commit_id}/${def.path}`
    : ''
  const hub = dataset.source === 'hub' || def?.git_url === ''

  return (
    <aside
      role="dialog"
      aria-label={`Task ${task.name}`}
      style={
        sheetWidth === null ? undefined : ({ '--sheet-w': `${sheetWidth}px` } as CSSProperties)
      }
      className="fixed top-12 right-0 bottom-0 z-40 flex w-[min(var(--sheet-w,440px),100%)] flex-col border-l bg-card shadow-[-12px_0_32px_-16px_rgb(0_0_0/0.25)] max-md:top-0 max-md:w-[min(440px,100vw)] xl:w-[min(var(--sheet-w,560px),100%)]"
    >
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={t('datasets.taskSheet.resize')}
        aria-valuemin={SHEET_MIN}
        aria-valuemax={SHEET_MAX}
        aria-valuenow={currentWidth()}
        tabIndex={0}
        title={t('datasets.taskSheet.resizeTip')}
        onPointerDown={startResize}
        onKeyDown={onResizeKey}
        onDoubleClick={() => setSheetWidth(null)}
        className="absolute inset-y-0 -left-1 z-10 w-2 cursor-col-resize touch-none hover:bg-primary/40 focus-visible:bg-primary/40 focus-visible:outline-none max-md:hidden"
      />
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label="Close"
        title="Close"
        className="absolute top-3.5 right-3.5"
        onClick={onClose}
      >
        <X className="size-4" />
      </Button>
      <div className="border-b px-5 pt-4 pr-13 pb-3">
        <div className="flex flex-wrap items-center gap-2 font-mono text-sm font-semibold">
          {task.name}
          {task.difficulty && <DifficultyPill value={task.difficulty} />}
          {task.category && <CategoryTag value={task.category} />}
          {network && (
            <Tooltip
              label={
                network === 'Public'
                  ? t('datasets.taskSheet.networkPublic')
                  : t('datasets.taskSheet.networkNone')
              }
            >
              <Tag tabIndex={0} className="gap-1 font-sans">
                {network === 'Public' ? <Globe className="size-3" /> : <Lock className="size-3" />}
                {network}
              </Tag>
            </Tooltip>
          )}
        </div>
        <p className="mt-0.5 text-xs text-muted-foreground">
          {titleOf(dataset)} · {SOURCE_LABEL[dataset.source]} · {shortVersion(dataset.version)}
        </p>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-5 text-[13px]">
        <Label className="mt-3">Instruction</Label>
        {definition.isPending ? (
          <Skeleton className="h-20" />
        ) : def?.instruction ? (
          <div className="rounded-lg border px-3 py-2.5 leading-relaxed whitespace-pre-wrap">
            {def.instruction}
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">
            {t('datasets.taskSheet.instructionFailed')}
          </p>
        )}
        {!!(def?.fail_to_pass?.length || def?.pass_to_pass?.length) && (
          <>
            <Label>Tests</Label>
            {(
              [
                ['Fail to pass', def?.fail_to_pass],
                ['Pass to pass', def?.pass_to_pass],
              ] as const
            ).map(
              ([label, tests]) =>
                !!tests?.length && (
                  <p key={label} className="text-xs break-words text-muted-foreground">
                    {label} {tests.length} · <span className="font-mono">{tests.join(', ')}</span>
                  </p>
                ),
            )}
          </>
        )}

        <Label>Resolved</Label>
        {rate !== null && stat ? (
          <>
            <div className="flex items-center gap-2">
              <Meter value={rate} fill={TONE_FILL[rateTone(rate)]} width={140} />
              <span className="font-mono text-[12.5px] tabular-nums">{pct(rate)}</span>
              <span className="text-xs text-muted-foreground">
                {t('datasets.taskSheet.solvedIn', { solved: stat.solved, attempts: stat.attempts })}
              </span>
            </div>
            <Label>Solve time</Label>
            {stat.solved && stat.solve_time ? (
              <SolveTiles
                value={stat.solve_time}
                format={taskDuration}
                best={stat.fastest}
                tip={t('datasets.taskSheet.fastestTip')}
                runs={runs}
              />
            ) : (
              <p className="text-xs text-muted-foreground">{t('datasets.taskSheet.noSolveTime')}</p>
            )}
            <Label>Solve cost</Label>
            {!stat.solved ? (
              <p className="text-xs text-muted-foreground">{t('datasets.taskSheet.noSolveCost')}</p>
            ) : stat.solve_cost ? (
              <SolveTiles
                value={stat.solve_cost}
                format={taskUsd}
                best={stat.cheapest}
                tip={t('datasets.taskSheet.cheapestTip')}
                runs={runs}
              />
            ) : (
              <p className="text-xs text-muted-foreground">{t('datasets.taskSheet.noCost')}</p>
            )}
          </>
        ) : (
          <p className="text-xs text-muted-foreground">
            {statsNote
              ? unfetchedText(statsNote === unfetchedText(true), 'stats')
              : t('datasets.taskSheet.noRuns')}
          </p>
        )}

        <Environment task={task} toml={def?.task_toml ?? null} />

        <div className="mt-4 flex items-center gap-2">
          <p className="text-sm font-medium">Recent runs</p>
          <Segmented
            aria-label={t('datasets.taskSheet.resultFilter')}
            size="sm"
            className="ml-auto"
            value={filter}
            onValueChange={(value) => setFilter(value as RecentFilter)}
          >
            <SegmentedItem value="all">All</SegmentedItem>
            <SegmentedItem value="resolved">Resolved</SegmentedItem>
            <SegmentedItem value="failed">Failed</SegmentedItem>
          </Segmented>
        </div>
        {recent.data?.length ? (
          <div className="mt-1.5 flex flex-col gap-1">
            {recent.data.map((row) => {
              const label = runLabelOf(row, runs)
              return (
                <Link
                  key={row.id}
                  to={repeatPath(row.experiment_id, row.variant_id, row.id)}
                  title={t('datasets.taskSheet.problemLink', { run: label })}
                  onClick={(event) => {
                    if (!isPlainClick(event)) return
                    event.preventDefault()
                    void openTrial(row)
                  }}
                  className="grid grid-cols-[16px_minmax(0,1fr)_auto] items-baseline gap-2 rounded-[4px] text-[12.5px] hover:bg-secondary"
                >
                  <span
                    className={`font-bold ${MARKS[row.result].className}`}
                    title={MARKS[row.result].label}
                    aria-label={MARKS[row.result].label}
                  >
                    {MARKS[row.result].sign}
                  </span>
                  <span className="truncate text-primary">{label}</span>
                  <span className="font-mono text-xs whitespace-nowrap text-muted-foreground">
                    {row.started_at ? stampOf(row.started_at) : '–'}
                  </span>
                </Link>
              )
            })}
          </div>
        ) : (
          <p className="mt-1.5 text-xs text-muted-foreground">
            {recent.isPending
              ? '…'
              : recent.isError && recent.data === undefined
                ? unfetchedText(true)
                : t('datasets.taskSheet.none')}
          </p>
        )}

        <Label>{t('datasets.taskSheet.includedIn')}</Label>
        <div className="flex flex-wrap gap-1">
          {including.length ? (
            including.map((set) => (
              <button
                key={set.id}
                type="button"
                className="rounded-[4px] outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
                onClick={() => onOpenTaskSet(set.id)}
              >
                <Tag className="hover:text-foreground">{set.name}</Tag>
              </button>
            ))
          ) : (
            <span className="text-xs text-muted-foreground">
              {includingKnown
                ? t('datasets.taskSheet.none')
                : unfetchedText(setsFailed || includingFailed)}
            </span>
          )}
        </div>
      </div>

      <div className="flex flex-wrap justify-end gap-2 border-t px-5 py-3">
        {onTogglePick && (
          <Button variant="secondary" size="sm" onClick={onTogglePick}>
            {picked ? 'Unselect' : 'Select'}
          </Button>
        )}
        <Button variant="secondary" size="sm" onClick={onClose}>
          Close
        </Button>
        {github ? (
          <Button variant="secondary" size="sm" asChild>
            <a href={github} target="_blank" rel="noreferrer">
              Open in GitHub
            </a>
          </Button>
        ) : (
          <span title={hub ? t('datasets.taskSheet.hubNoGit') : undefined}>
            <Button variant="secondary" size="sm" disabled>
              Open in GitHub
            </Button>
          </span>
        )}
      </div>
    </aside>
  )
}

function SolveTiles({
  value,
  format,
  best,
  tip,
  runs,
}: {
  value: SolveStat
  format: (n: number) => string
  best: TrialRef | null
  tip: string
  runs: RunSummary[]
}) {
  const { t } = useTranslation()
  const openTrial = useOpenTrial()
  const label = best ? runLabelOf(best, runs) : ''
  return (
    <>
      <div className="grid grid-cols-3 gap-2">
        {(
          [
            ['Avg', value.avg],
            ['Min', value.min],
            ['Max', value.max],
          ] as const
        ).map(([name, n]) => (
          <div key={name} className="min-w-0 rounded-lg border px-2.5 py-2">
            <p className="text-[11.5px] text-muted-foreground">{name}</p>
            <p className="mt-0.5 text-[15px] font-semibold tabular-nums">{format(n)}</p>
            {name === 'Min' && best && (
              <RouterTextLink
                to={repeatPath(best.experiment_id, best.variant_id, best.id)}
                title={`${label} · ${tip}`}
                className="mt-0.5 block truncate text-[11.5px]"
                onClick={(event) => {
                  if (!isPlainClick(event)) return
                  event.preventDefault()
                  void openTrial(best)
                }}
              >
                {label}
              </RouterTextLink>
            )}
          </div>
        ))}
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        {t('datasets.taskSheet.solveBasis', { count: value.count })}
      </p>
    </>
  )
}

function Environment({ task, toml }: { task: DatasetTask; toml: string | null }) {
  const { t } = useTranslation()
  const env = task.environment
  if (!env)
    return (
      <>
        <Label>Environment</Label>
        <p className="text-xs text-muted-foreground">
          {t('datasets.taskSheet.environmentPending')}
        </p>
      </>
    )
  const resources = [
    env.cpus !== null && `${env.cpus} CPU`,
    env.memory_mb !== null && `${envGb(env.memory_mb)} memory`,
    env.storage_mb !== null && `${envGb(env.storage_mb)} storage`,
  ].filter(Boolean)
  const rows: [string, React.ReactNode][] = [
    ['Agent network', networkOf(task.network_mode) ?? 'Public'],
    ['Verifier network', networkOf(env.verifier_network_mode) ?? 'Public'],
  ]
  if (env.agent_timeout_sec !== null)
    rows.push(['Agent timeout', envDuration(env.agent_timeout_sec)])
  if (env.verifier_timeout_sec !== null)
    rows.push(['Verifier timeout', envDuration(env.verifier_timeout_sec)])
  if (env.build_timeout_sec !== null)
    rows.push(['Build timeout', envDuration(env.build_timeout_sec)])
  if (resources.length) rows.push(['Resources', resources.join(' · ')])
  if (env.verifier_environment_mode)
    rows.push([
      'Verifier env',
      env.verifier_environment_mode === 'separate' ? 'Separate' : 'Shared',
    ])
  if (env.artifacts?.length)
    rows.push(['Artifacts', <span className="font-mono text-xs">{env.artifacts.join(' ')}</span>])
  const line = [
    env.agent_timeout_sec !== null && `Agent ${envDuration(env.agent_timeout_sec)}`,
    env.verifier_timeout_sec !== null && `Verifier ${envDuration(env.verifier_timeout_sec)}`,
    env.cpus !== null && `${env.cpus} CPU`,
    env.memory_mb !== null && envGb(env.memory_mb),
    env.storage_mb !== null && envGb(env.storage_mb),
  ].filter(Boolean)
  return (
    <>
      <Label>Environment</Label>
      {line.length > 0 && <p className="mb-1.5 text-[12.5px]">{line.join(' · ')}</p>}
      <Collapsible className="rounded-lg border px-3 py-2">
        <CollapsibleTrigger>{t('datasets.taskSheet.details')}</CollapsibleTrigger>
        <CollapsibleContent className="mt-2">
          <KeyValue>
            {rows.map(([label, value]) => (
              <KeyValueRow key={label} label={label}>
                {value}
              </KeyValueRow>
            ))}
          </KeyValue>
          {toml && (
            <>
              <p className="mt-2.5 mb-1.5 text-xs text-muted-foreground">
                {t('datasets.taskSheet.tomlSource')}
              </p>
              <pre className="font-mono text-xs whitespace-pre-wrap">{toml}</pre>
            </>
          )}
        </CollapsibleContent>
      </Collapsible>
    </>
  )
}
