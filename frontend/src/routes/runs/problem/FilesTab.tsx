import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'

import {
  useProblemFiles,
  useProblemRaw,
  type ProblemDetail,
  type ScoreConfig,
  type TrialFile,
} from '@/api/queries/runs'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { CodePanel } from '@/components/ui/code-panel'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import { MarkdownBody } from '@/components/MarkdownBody'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tag } from '@/components/ui/tag'
import i18n from '@/i18n'
import { cn } from '@/lib/utils'
import { hint } from '@/routes/runs/components/Section'
import { isAccuracy } from '@/routes/runs/scoring'

/**
 * Longer files show only their beginning; same limit as
 * trace bodies (`TRACE_BODY_LIMIT` in `api/runs.py`).
 */
export const PREVIEW_CHARS = 65_536

/**
 * Leading group order: the three most viewed first, other directories after by name.
 * Folding other names into `trial` would show `logs/x.txt` and `tmp/x.txt` as the same row.
 */
const KNOWN_GROUPS = ['agent/', 'verifier/', 'artifacts/']

/** Group for files placed directly in the trial directory. */
const ROOT_GROUP = 'trial/'

function groupOf(path: string) {
  const at = path.indexOf('/')
  return at === -1 ? ROOT_GROUP : `${path.slice(0, at)}/`
}

function groupsOf(files: TrialFile[]) {
  const found = [...new Set(files.map((file) => groupOf(file.path)))]
  const rank = (group: string) => {
    if (group === ROOT_GROUP) return -1
    const at = KNOWN_GROUPS.indexOf(group)
    return at === -1 ? KNOWN_GROUPS.length : at
  }
  return found.sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))
}

/**
 * Row name: the path without its group; using only the
 * last segment would make nested files look alike.
 */
function labelOf(path: string) {
  const at = path.indexOf('/')
  return at === -1 ? path : path.slice(at + 1)
}

function bytes(size: number) {
  return size >= 1024 ? `${(size / 1024).toFixed(1)} KB` : `${size} B`
}

type Kind = 'json' | 'md' | 'log'

function kindOf(path: string): Kind {
  if (path.endsWith('.json') || path.endsWith('.jsonl')) return 'json'
  return path.endsWith('.md') ? 'md' : 'log'
}

const KIND_DOT: Record<Kind, string> = {
  json: 'bg-chart-4',
  md: 'bg-chart-2',
  log: 'bg-chart-3',
}

/**
 * Viewer title; files directly in the trial directory
 * get the group name too, matching the `trial/` group.
 */
function titleOf(path: string) {
  return path.includes('/') ? path : `${ROOT_GROUP}${path}`
}

/**
 * First file to open: the exception for crashed trials, the verifier output for score runs and
 * failed pass-rate trials, otherwise `result.json`.
 */
function leadFile(
  problem: ProblemDetail | null,
  files: TrialFile[],
  scoring: ScoreConfig,
): [string | null, string | null] {
  const has = (path: string) => files.some((file) => file.path === path && file.text)
  if (problem?.exception_type && has('exception.txt')) {
    return [
      'exception.txt',
      i18n.t('runs.filesTab.leadException', { exception: problem.exception_type }),
    ]
  }
  if (!isAccuracy(scoring) && problem && has('verifier/test-stdout.txt')) {
    return ['verifier/test-stdout.txt', i18n.t('runs.filesTab.leadVerifier')]
  }
  if (problem?.resolved === false && has('verifier/test-stdout.txt')) {
    return ['verifier/test-stdout.txt', i18n.t('runs.filesTab.leadFailed')]
  }
  if (has('result.json')) return ['result.json', null]
  return [files.find((file) => file.text)?.path ?? null, null]
}

/**
 * Open files a trial left; each trial has a different
 * set, so the list is whatever the query returns.
 */
export function FilesTab({
  runId,
  task,
  problem,
  live,
  chosen,
  onChoose,
  scoring,
}: {
  runId: string
  task: string
  problem: ProblemDetail | null
  live: boolean
  chosen: string | null
  onChoose: (path: string) => void
  scoring: ScoreConfig
}) {
  const { t } = useTranslation()
  const { data: files = [], isPending, error } = useProblemFiles(runId, task, live)
  const [lead, reason] = leadFile(problem, files, scoring)

  if (live)
    return (
      <Empty>
        <EmptyTitle>{t('runs.filesTab.live')}</EmptyTitle>
      </Empty>
    )
  if (isPending) return <Skeleton className="h-64" />
  if (error)
    return (
      <Empty>
        <EmptyTitle>{t('runs.filesTab.listFailed', { message: error.message })}</EmptyTitle>
      </Empty>
    )
  if (files.length === 0)
    return (
      <Empty>
        <EmptyTitle>{t('runs.filesTab.noFiles')}</EmptyTitle>
      </Empty>
    )

  const openable = (path: string | null) =>
    files.some((file) => file.path === path && file.text) ? path : null
  const path = openable(chosen) ?? lead
  const file = files.find((one) => one.path === path) ?? null
  // The flag means "start here", so it marks only exceptions and pass-rate failures;
  // continuous-score runs open the verifier output for every problem.
  const flagged =
    Boolean(problem?.exception_type) || (isAccuracy(scoring) && problem?.resolved === false)

  return (
    <>
      <div className="grid grid-cols-[330px_minmax(0,1fr)] items-start gap-4 max-[900px]:grid-cols-1">
        <Tabs
          orientation="vertical"
          value={path ?? ''}
          onValueChange={onChoose}
          className="min-w-0"
        >
          <TabsList
            aria-label={t('runs.filesTab.filesLabel')}
            className="rounded-lg data-[orientation=vertical]:w-full"
          >
            {groupsOf(files).map((group) => (
              <div key={group} role="group" aria-label={group} className="contents">
                <p className="px-2.5 pt-2 pb-1 font-mono text-xs font-semibold text-muted-foreground">
                  {group}
                </p>
                {files
                  .filter((one) => groupOf(one.path) === group)
                  .map((one) => (
                    <TabsTrigger
                      key={one.path}
                      value={one.path}
                      disabled={!one.text}
                      title={one.text ? one.path : t('runs.filesTab.notText')}
                      className="w-full min-w-0"
                    >
                      <span className="flex min-w-0 items-center gap-1.5">
                        <i
                          aria-hidden
                          className={cn(
                            'inline-block size-2 shrink-0 rounded-[2px]',
                            one.text ? KIND_DOT[kindOf(one.path)] : 'bg-subtle',
                          )}
                        />
                        <span className="truncate font-mono text-xs">{labelOf(one.path)}</span>
                        {one.path === lead && flagged && (
                          <Tag color="amber">{t('runs.filesTab.startHere')}</Tag>
                        )}
                      </span>
                      <span className="font-mono text-xs text-muted-foreground">
                        {bytes(one.size)}
                      </span>
                    </TabsTrigger>
                  ))}
              </div>
            ))}
          </TabsList>
        </Tabs>
        {path === null || file === null ? (
          <Empty>
            <EmptyTitle>{t('runs.filesTab.noOpenable')}</EmptyTitle>
          </Empty>
        ) : (
          <Viewer
            key={path}
            runId={runId}
            task={task}
            file={file}
            note={path === lead ? reason : null}
          />
        )}
      </div>
      <p className={`${hint} mt-2`}>{t('runs.filesTab.note')}</p>
    </>
  )
}

function Viewer({
  runId,
  task,
  file,
  note,
}: {
  runId: string
  task: string
  file: TrialFile
  note: string | null
}) {
  const { t } = useTranslation()
  const { data, isPending, error } = useProblemRaw(runId, task, file.path)
  const [wrap, setWrap] = useState(false)
  const [raw, setRaw] = useState(false)
  const [copied, setCopied] = useState<'idle' | 'done' | 'failed'>('idle')
  const content = data ?? ''
  const truncated = content.length > PREVIEW_CHARS
  const shown = truncated ? content.slice(0, PREVIEW_CHARS) : content
  const kind = kindOf(file.path)
  const lines = content === '' ? 0 : content.split('\n').length

  const copy = () => {
    navigator.clipboard
      .writeText(content)
      .then(() => {
        setCopied('done')
        setTimeout(() => setCopied('idle'), 1200)
      })
      .catch(() => setCopied('failed'))
  }
  const download = () => {
    const url = URL.createObjectURL(new Blob([content], { type: 'text/plain' }))
    const link = document.createElement('a')
    link.href = url
    link.download = file.path.split('/').pop() ?? file.path
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }

  return (
    <section className="min-w-0 overflow-hidden rounded-lg border bg-card">
      <div className="flex flex-wrap items-start justify-between gap-2 border-b px-4 py-3">
        <div className="min-w-0">
          <h2 className="truncate font-mono text-[13px] font-semibold">{titleOf(file.path)}</h2>
          <span className={hint}>
            {kind.toUpperCase()} · {bytes(file.size)}
            {data !== undefined && ` · ${lines} lines`}
            {truncated && ` · ${t('runs.filesTab.previewOnly')}`}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {kind === 'md' && (
            <Segmented
              size="sm"
              aria-label={t('runs.filesTab.viewLabel')}
              value={raw ? 'raw' : 'rendered'}
              onValueChange={(value) => setRaw(value === 'raw')}
            >
              <SegmentedItem value="rendered">Rendered</SegmentedItem>
              <SegmentedItem value="raw">Raw</SegmentedItem>
            </Segmented>
          )}
          {(kind !== 'md' || raw) && (
            <label className="flex items-center gap-2 text-xs">
              <Switch checked={wrap} onCheckedChange={setWrap} aria-label="Wrap" />
              <span>Wrap</span>
            </label>
          )}
          <Button variant="secondary" size="xs" disabled={data === undefined} onClick={copy}>
            {copied === 'done'
              ? 'Copied'
              : copied === 'failed'
                ? t('runs.filesTab.copyFailed')
                : 'Copy'}
          </Button>
          <Button variant="secondary" size="xs" disabled={data === undefined} onClick={download}>
            Download
          </Button>
        </div>
      </div>
      <div className="p-4">
        {note && (
          <Alert tone="info" className="mb-2">
            <AlertDescription>{note}</AlertDescription>
          </Alert>
        )}
        {isPending ? (
          <Skeleton className="h-40" />
        ) : error ? (
          <p className="text-[13px] text-muted-foreground">
            {t('runs.filesTab.rawFailed', { message: error.message })}
          </p>
        ) : kind === 'md' && !raw ? (
          <div className="text-[13px]">
            <MarkdownBody>{shown}</MarkdownBody>
          </div>
        ) : (
          <CodeLines
            text={shown}
            kind={kind}
            wrap={wrap}
            // The verifier output starts with install logs and
            // ends with what matters, so only it opens at the end.
            toEnd={file.path === 'verifier/test-stdout.txt'}
          />
        )}
      </div>
    </section>
  )
}

/** One JSON token, distinguishing only keys, strings, numbers and booleans. */
const JSON_TOKEN =
  /("(?:\\.|[^"\\])*")(\s*:)?|(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)|\b(true|false|null)\b/g

const TOKEN_TONE = {
  key: 'text-[oklch(0.8_0.13_250)]',
  string: 'text-[oklch(0.84_0.14_145)]',
  number: 'text-[oklch(0.85_0.14_70)]',
  literal: 'text-[oklch(0.8_0.14_320)]',
}

function jsonParts(text: string) {
  const parts: ReactNode[] = []
  let at = 0
  for (const match of text.matchAll(JSON_TOKEN)) {
    const [whole, quoted, colon, number] = match
    if (match.index > at) parts.push(text.slice(at, match.index))
    const token =
      quoted !== undefined
        ? colon
          ? 'key'
          : 'string'
        : number !== undefined
          ? 'number'
          : 'literal'
    parts.push(
      <span key={match.index} data-token={token} className={TOKEN_TONE[token]}>
        {quoted ?? whole}
      </span>,
    )
    if (colon) parts.push(colon)
    at = match.index + whole.length
  }
  parts.push(text.slice(at))
  return parts
}

type LineTone = 'error' | 'warn' | 'good' | 'muted'

/**
 * Meaning of a log line, first match wins, since outputs carry no ANSI colors.
 * `(best-effort)` means Harbor moved on, so it is a warning.
 */
const LINE_TONES: [RegExp, LineTone][] = [
  [
    /^(Traceback \(most recent call last\):|Command failed|Failed to |FAILED |.*Error: |E\s{2,}|>\s{2,})|\bFAILED\b|\[error\]/,
    'error',
  ],
  [/\(best-effort\)|warnings summary|Warning|\[warn\]/, 'warn'],
  [/^(Pod .* is ready!|Successfully uploaded |PASSED )|^=+ \d+ passed/, 'good'],
  // Traceback frames and pod wait lines repeat many times, so they are muted.
  [/^(Pod status: Pending |\s{2,}File "|\s{4,})/, 'muted'],
]

const LINE_CLASS: Record<LineTone, string> = {
  error: 'bg-(--code-error)/16 text-(--code-error)',
  warn: 'bg-[oklch(0.84_0.12_80)]/14 text-[oklch(0.84_0.09_75)]',
  good: 'text-[oklch(0.84_0.09_150)]',
  muted: 'text-(--code-muted)',
}

function toneOf(line: string) {
  return LINE_TONES.find(([pattern]) => pattern.test(line))?.[1]
}

function CodeLines({
  text,
  kind,
  wrap,
  toEnd,
}: {
  text: string
  kind: Kind
  wrap: boolean
  toEnd: boolean
}) {
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (toEnd && box.current) box.current.scrollTop = box.current.scrollHeight
  }, [toEnd, text])

  return (
    <CodePanel className="leading-5">
      <div ref={box} className="max-h-[640px] overflow-auto">
        {text.split('\n').map((line, index) => {
          const tone = kind === 'log' ? toneOf(line) : undefined
          return (
            <div key={index} data-line-tone={tone} className="grid grid-cols-[48px_minmax(0,1fr)]">
              <span className="border-r border-white/10 pr-2.5 text-right text-(--code-muted) tabular-nums select-none">
                {index + 1}
              </span>
              <span
                className={cn(
                  'min-w-0 px-3',
                  wrap ? 'break-words whitespace-pre-wrap' : 'whitespace-pre',
                  tone && LINE_CLASS[tone],
                )}
              >
                {kind === 'json' ? jsonParts(line) : line}
                {line === '' && ' '}
              </span>
            </div>
          )
        })}
      </div>
    </CodePanel>
  )
}
