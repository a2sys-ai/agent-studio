import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { useTrialRollout, type Rollout, type SpanStep } from '@/api/queries/rollouts'
import { useInheritedSpans, useTrace } from '@/api/queries/runs'
import { benchmarkSpanSource } from '@/api/queries/spanSource'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { ForkDialog } from '@/routes/fork/ForkDialog'
import { kindLabelOf, problemPathOf, type ForkPlace } from '@/routes/fork/format'
import { forkPointOf, useForkTree, useRolloutChain } from '@/routes/fork/lineage'
import { ForkCompare, type CompareSide, type ForkAt } from '@/routes/trace/ForkCompare'
import { TraceExplorer, type ForkLinkOf, type TestsFailed } from '@/routes/trace/TraceExplorer'

/**
 * Trace tab of the problem and fork screens: side by side with a fork when one exists,
 * otherwise the span tree. The fork screen (`rolloutId`) always pairs with its parent.
 */
export function TraceView({
  runId,
  trial,
  live,
  collectsTrace,
  runtime,
  forked,
  place,
  rolloutId,
  span,
  testsFailed,
}: {
  runId: string
  trial: string
  live: boolean
  /**
   * Whether this is a fork run, whose inherited spans are fetched and prepended.
   * undefined until the run loads, and nothing is drawn meanwhile.
   */
  forked: boolean | undefined
  /**
   * Whether the runtime can promise spans (`RuntimeRead.collects_trace`).
   * When false, the collection switch is not suggested.
   */
  collectsTrace?: boolean
  /** Runtime the run used, named in the empty-state note of runtimes that do not promise spans */
  runtime?: string | null
  /** Experiment and Run group used to build the new fork's address */
  place?: ForkPlace
  /** On the fork screen, that fork's rollout; its lineage leads to the parent and original trial */
  rolloutId?: string | null
  /** Span the URL points to, selected first */
  span?: string | null
  /**
   * For problems that failed in tests, the count and
   * Overview address (same name in `TraceExplorer`)
   */
  testsFailed?: TestsFailed | null
}) {
  const { t } = useTranslation()
  const trace = useTrace(runId, trial, live)
  // Wait for inherited spans of fork runs (or for knowing whether it is a fork),
  // since the first selection and folding come from the first model.
  const inherited = useInheritedSpans(runId, trial, forked === true)
  const waiting = trace.isPending || forked === undefined || (forked && inherited.isPending)
  // A fork whose inherited part was not received is not drawn as an empty trace.
  const error = trace.error ?? (forked ? inherited.error : null)
  const nodes = useMemo(
    () => [...(inherited.data ?? []), ...(trace.data?.nodes ?? [])],
    [inherited.data, trace.data],
  )
  // Draw nothing on query failure, without a trial or
  // while waiting, even if an earlier list was loaded.
  const shown = useMemo(
    () => (trial && trace.isSuccess && !error && !waiting ? nodes : []),
    [trial, trace.isSuccess, error, waiting, nodes],
  )
  const source = useMemo(() => benchmarkSpanSource(runId, trial), [runId, trial])

  // Step to fork from; running runs have unfinished records, so they offer no fork entry.
  const [forkAt, setForkAt] = useState<ForkAt | null>(null)
  const compare = useCompare({ runId, trial, live, rolloutId })
  const forkLinkOf = useForkLinkOf({ runId, trial, live, rolloutId, place })
  const [mode, setMode] = useState<'side' | 'single'>('side')

  const single = (
    <TraceExplorer
      source={source}
      nodes={shown}
      live={live}
      onFork={live ? undefined : (point) => setForkAt({ runId, trial, point })}
      forkLinkOf={forkLinkOf}
      counted={waiting && trial && trace.isSuccess ? (trace.data?.nodes ?? []) : undefined}
      picked={span}
      testsFailed={testsFailed}
    >
      {!trial ? (
        <Blank title={t('trace.view.noTrialTitle')}>{t('trace.view.noTrialBody')}</Blank>
      ) : waiting ? (
        <Skeleton className="m-4 h-64" />
      ) : error ? (
        <Blank title={t('trace.view.loadFailed')}>{error.message}</Blank>
      ) : nodes.length === 0 ? (
        // Every runtime with false today relies on a dump its agent repo writes, as the text says
        // (`RUNTIMES` in `services/runs.py`).
        collectsTrace === false ? (
          <Blank title={t('trace.view.noPromiseTitle')}>
            {t('trace.view.noPromiseBody')}
            {runtime && <span className="font-mono"> ({runtime})</span>}
          </Blank>
        ) : (
          <Blank title={t('trace.view.noSpansTitle')}>{t('trace.view.noSpansBody')}</Blank>
        )
      ) : null}
    </TraceExplorer>
  )

  return (
    <>
      {compare ? (
        <div className="grid gap-4">
          <div className="flex flex-wrap items-center gap-3">
            <Segmented
              size="sm"
              aria-label={t('trace.view.modeLabel')}
              value={mode}
              onValueChange={(value) => setMode(value as 'side' | 'single')}
            >
              <SegmentedItem value="side">{t('trace.view.side')}</SegmentedItem>
              <SegmentedItem value="single">{t('trace.view.single')}</SegmentedItem>
            </Segmented>
            {mode === 'side' && (
              <label className="flex items-center gap-2 text-xs text-muted-foreground">
                {compare.pickLabel}
                <Select value={compare.picked} onValueChange={compare.pick}>
                  <SelectTrigger
                    size="sm"
                    aria-label={compare.pickLabel}
                    className="w-auto max-w-[420px]"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {compare.options.map((option) => (
                      <SelectItem key={option.value} value={option.value}>
                        {option.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </label>
            )}
            <span className="ml-auto text-xs text-muted-foreground">
              {mode === 'side' ? t('trace.view.sideHint') : t('trace.view.singleHint')}
            </span>
          </div>
          {mode === 'side' ? (
            <ForkCompare
              key={compare.picked}
              left={compare.left}
              right={compare.right}
              point={compare.point}
              onFork={setForkAt}
            />
          ) : (
            single
          )}
        </div>
      ) : (
        single
      )}

      {forkAt && (
        <ForkDialog
          runId={forkAt.runId}
          trial={forkAt.trial}
          point={forkAt.point}
          place={place}
          onClose={() => setForkAt(null)}
        />
      )}
    </>
  )
}

/**
 * Address of the fork that made the edit in the selected span's edit block.
 * Searches forks from this trial, or the parent lineage on the fork screen.
 */
function useForkLinkOf({
  runId,
  trial,
  live,
  rolloutId,
  place,
}: {
  runId: string
  trial: string
  live: boolean
  rolloutId?: string | null
  place?: ForkPlace
}): ForkLinkOf | undefined {
  const forkView = rolloutId !== undefined
  const own = useTrialRollout(forkView || live ? '' : runId, forkView ? null : trial)
  const tree = useForkTree(forkView ? null : (own.data?.id ?? null))
  const chain = useRolloutChain(forkView ? (rolloutId ?? null) : null)
  const forks = forkView ? chain.filter((one) => one.forked_from) : tree
  if (forks.length === 0) return undefined
  return (step, edit) => {
    const fork = forks.find((one) => {
      const from = one.forked_from
      if (!from || from.part !== step.part || from.step_id !== step.step_id) return false
      const edits = (
        one.spec as { edits?: { type?: string; tool_call_id?: string | null }[] } | null
      )?.edits
      return edits
        ? edits.some(
            (one) =>
              one.type === edit.type && (one.tool_call_id ?? null) === (edit.tool_call_id ?? null),
          )
        : (one.edit_kind ?? '').split('+').includes(edit.type)
    })
    return fork ? problemPathOf(fork, place) : null
  }
}

type Option = { value: string; label: string }

/**
 * The two sides to compare: original problem and picked fork on the problem screen,
 * picked ancestor and this fork on the fork screen; null when there is no fork to compare.
 */
function useCompare({
  runId,
  trial,
  live,
  rolloutId,
}: {
  runId: string
  trial: string
  live: boolean
  rolloutId?: string | null
}) {
  const { t } = useTranslation()
  const forkView = rolloutId !== undefined
  const own = useTrialRollout(forkView || live ? '' : runId, forkView ? null : trial)
  const tree = useForkTree(forkView ? null : (own.data?.id ?? null))
  const chain = useRolloutChain(forkView ? (rolloutId ?? null) : null)
  const [chosen, setChosen] = useState<string | null>(null)

  const byId = new Map<string, Rollout>([...tree, ...chain].map((one) => [one.id, one]))
  const label = (fork: Rollout) =>
    t('trace.view.forkLabel', {
      step: fork.forked_from?.step_id,
      kind: kindLabelOf(fork.edit_kind),
    })

  if (!forkView) {
    const root = own.data
    if (!root || tree.length === 0) return null
    const options: Option[] = tree.map((fork) => ({
      value: fork.id,
      label: `fork · ${label(fork)}${fork.forked_from?.rollout_id !== root.id ? t('trace.view.forkOfFork') : ''} · ${fork.status}`,
    }))
    const picked =
      tree.find((fork) => fork.id === chosen) ??
      tree.find((fork) => fork.status === 'completed') ??
      tree[0]
    const point = forkPointOf(picked, root, byId)
    if (!point) return null
    return {
      pickLabel: t('trace.view.pickRight'),
      options,
      picked: picked.id,
      pick: setChosen,
      left: { name: t('trace.view.original'), rollout: root, forkedAt: null } satisfies CompareSide,
      right: {
        name: `fork · ${label(picked)}`,
        rollout: picked,
        forkedAt: picked.forked_from,
      } satisfies CompareSide,
      point: point as SpanStep,
    }
  }

  const [self, ...ancestors] = chain
  const root = ancestors.at(-1)
  if (!self?.forked_from || !root || root.forked_from) return null
  const parent = ancestors[0].forked_from ? ancestors[0] : null
  const options: Option[] = [
    ...(parent
      ? [{ value: parent.id, label: t('trace.view.parentFork', { label: label(parent) }) }]
      : []),
    { value: root.id, label: t('trace.view.original') },
  ]
  const base = (chosen && byId.get(chosen)) || parent || root
  const point = base === root ? forkPointOf(self, root, byId) : self.forked_from
  if (!point) return null
  return {
    pickLabel: t('trace.view.pickLeft'),
    options,
    picked: base.id,
    pick: setChosen,
    left: {
      name:
        base === root
          ? t('trace.view.original')
          : t('trace.view.parentFork', { label: label(base) }),
      rollout: base,
      forkedAt: base.forked_from,
    } satisfies CompareSide,
    right: {
      name: t('trace.view.thisFork', { label: label(self) }),
      rollout: self,
      forkedAt: self.forked_from,
    },
    point: { part: point.part, step_id: point.step_id },
  }
}

function Blank({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <Empty>
      <EmptyTitle>{title}</EmptyTitle>
      <EmptyDescription>{children}</EmptyDescription>
    </Empty>
  )
}
