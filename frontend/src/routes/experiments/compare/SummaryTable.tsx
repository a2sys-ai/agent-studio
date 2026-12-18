import { Ellipsis, Pencil } from 'lucide-react'
import { Fragment, useState } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import type { CompareGroup, CompareResult } from '@/api/queries/insights'
import { InfoTip } from '@/components/InfoTip'
import i18n from '@/i18n'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { StatusPill } from '@/components/ui/status-pill'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tag } from '@/components/ui/tag'
import { useUserLabel } from '@/lib/userLabel'
import {
  checkStateOf,
  countedOf,
  droppedOf,
  groupNameOf,
  MAX_COMPARED,
  type CompareOrder,
  type CompareSetup,
} from '@/routes/experiments/compare/selection'
import { ConditionBadge, MetricDelta, Muted, PointsDelta } from '@/routes/experiments/compare/parts'
import type { ScoreConfig } from '@/api/queries/runs'
import {
  continuousScoringOf,
  formatScore,
  formatScoreDelta,
  formatScoreSpread,
  scoreTipOf,
} from '@/routes/runs/scoring'
import { deltaWhy, METRIC_TEXT, SUB, VERDICT_BUTTON } from '@/routes/experiments/compare/labels'
import {
  isLive,
  pct,
  shortTasksetLabel,
  variantLabelOf,
  variantStatusOf,
  type Variant,
} from '@/routes/experiments/stats'
import {
  intervalOf,
  pointsOf,
  successPointsText,
  VERDICT_HINT,
  verdictHintOf,
  VERDICT_LABEL,
  WITHHELD_HINT,
  type TrialMetric,
} from '@/routes/insights/compare/format'

/** Must match when `_success_delta` in `services/compare.py` gives no verdict. */
const verdictRuleOf = (scored: boolean) =>
  i18n.t('experiments.summaryTable.verdictRule', { limited: verdictHintOf('limited', scored) })

const COLUMNS: { metric: TrialMetric; label: string }[] = [
  { metric: 'cost_usd', label: 'Cost / task' },
  { metric: 'tokens_input', label: 'Input tok' },
  { metric: 'tokens_output', label: 'Output tok' },
  { metric: 'cache_hit_rate', label: 'Cache hit' },
  { metric: 'tool_calls', label: 'Tool / task' },
  { metric: 'llm_calls', label: 'LLM / task' },
  { metric: 'input_per_call', label: 'Input / call' },
]
const SPAN = COLUMNS.length + 4

export type SummaryActions = {
  onToggle: (id: string) => void
  onAll: (on: boolean) => void
  onBaseline: (id: string) => void
  onEditRuns: (id: string) => void
  onRemove: (id: string) => void
  onRename: (id: string, name: string) => void
  onDropDeleted: (id: string) => void
  onAddGroup: () => void
}

export function SummaryTable({
  experimentId,
  setup,
  order,
  result,
  pending,
  own,
  ownPending,
  experimentNames,
  tasksetName,
  candidates,
  actions,
}: {
  experimentId: string
  setup: CompareSetup
  order: CompareOrder
  result: CompareResult | undefined
  pending: boolean
  own: Map<string, CompareGroup | null>
  ownPending: boolean
  experimentNames: Map<string, string>
  tasksetName: string
  /** Runs of this taskset in other Experiments; null when unknown. */
  candidates: number | null
  actions: SummaryActions
}) {
  const { t } = useTranslation()
  const [calc, setCalc] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const compared = order.ids.filter((id) => order.checked.includes(id))
  const groupOf = (id: string) => {
    const index = compared.indexOf(id)
    return index < 0 || !result ? null : (result.groups[index] ?? null)
  }
  const selectable = order.ids.filter((id) => countedOf(setup, order.variants.get(id)!).length > 0)
  const allOn =
    selectable.length > 0 && order.checked.length >= Math.min(MAX_COMPARED, selectable.length)
  const room = MAX_COMPARED - order.checked.length
  const calcId = calc && calc !== order.base?.id && compared.includes(calc) ? calc : null
  const calcGroup = calcId ? groupOf(calcId) : null
  const baseGroup = order.base ? groupOf(order.base.id) : null
  // A compare covers one taskset, so it has one scoring type.
  const allRuns = order.ids.flatMap((id) => order.variants.get(id)?.repeats ?? [])
  const scoring = continuousScoringOf(allRuns)
  const method = allRuns[0]?.scoring_method ?? null

  return (
    <Table
      footer={
        calcGroup &&
        baseGroup &&
        result && (
          <CalcBlock
            result={result}
            group={calcGroup}
            base={baseGroup}
            name={groupNameOf(setup, order.variants.get(calcId!)!)}
            baseName={groupNameOf(setup, order.base!)}
            scoring={scoring}
            method={method}
          />
        )
      }
    >
      <TableHeader>
        <TableRow>
          <TableHead className="w-10">
            <Checkbox
              checked={allOn}
              disabled={selectable.length === 0}
              aria-label={t('experiments.summaryTable.checkLatest', { count: MAX_COMPARED })}
              onCheckedChange={(on) => actions.onAll(on === true)}
            />
          </TableHead>
          <TableHead>Run</TableHead>
          <TableHead numeric>
            <span className="inline-flex items-center gap-1.5">
              {scoring ? 'Score' : 'Success'}
              <InfoTip
                text={
                  scoring
                    ? `${scoreTipOf(scoring, method)} ${verdictRuleOf(true)}`
                    : verdictRuleOf(false)
                }
              />
            </span>
          </TableHead>
          {COLUMNS.map((column) => (
            <TableHead key={column.metric} numeric>
              {column.label}
            </TableHead>
          ))}
          <TableHead />
        </TableRow>
      </TableHeader>
      <TableBody>
        {order.ids.length === 0 && setup.deleted.length === 0 && (
          <TableRow>
            <TableCell colSpan={SPAN} className="whitespace-normal">
              <Muted>
                {order.hidden
                  ? t('experiments.summaryTable.allHidden', { count: order.hidden })
                  : t('experiments.summaryTable.noRuns')}
              </Muted>
            </TableCell>
          </TableRow>
        )}
        {order.ids.map((id) => {
          const variant = order.variants.get(id)!
          const on = order.checked.includes(id)
          const isBase = order.base?.id === id
          const external = variant.repeats[0].experiment_id !== experimentId
          // Without a compare request (one check) a row falls back to its own stats.
          const fromCompare = on && compared.length >= 2
          const group = fromCompare ? groupOf(id) : (own.get(id) ?? null)
          const check = checkStateOf(setup, order, id)
          return (
            <TableRow key={id} data-state={isBase ? 'selected' : undefined}>
              <TableCell>
                <Checkbox
                  checked={on}
                  disabled={check.disabled}
                  aria-label={check.label}
                  onCheckedChange={() => actions.onToggle(id)}
                />
              </TableCell>
              <TableCell>
                <div className="flex max-w-[440px] min-w-[240px] items-center gap-1.5">
                  {external && (
                    <Tag>
                      {experimentNames.get(variant.repeats[0].experiment_id) ?? 'Experiment'}
                    </Tag>
                  )}
                  {editing === id ? (
                    <Input
                      autoFocus
                      aria-label={t('experiments.summaryTable.groupName')}
                      defaultValue={groupNameOf(setup, variant)}
                      className="h-7"
                      onFocus={(event) => event.currentTarget.select()}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' && !event.nativeEvent.isComposing)
                          event.currentTarget.blur()
                      }}
                      onBlur={(event) => {
                        actions.onRename(id, event.currentTarget.value.trim())
                        setEditing(null)
                      }}
                    />
                  ) : (
                    <>
                      <span className="text-[13px] font-semibold whitespace-nowrap">
                        {groupNameOf(setup, variant)}
                      </span>
                      <Button
                        variant="ghost"
                        size="icon-xs"
                        aria-label={t('experiments.summaryTable.rename')}
                        title={t('experiments.summaryTable.rename')}
                        onClick={() => setEditing(id)}
                      >
                        <Pencil aria-hidden />
                      </Button>
                    </>
                  )}
                  <RunMeta setup={setup} variant={variant} isBase={isBase} group={group} />
                </div>
              </TableCell>
              <TableCell numeric>
                <SuccessCell
                  setup={setup}
                  variant={variant}
                  on={on}
                  isBase={isBase}
                  group={group}
                  pending={fromCompare ? pending : ownPending}
                  calcOpen={calcId === id}
                  onCalc={() => setCalc(calcId === id ? null : id)}
                  scoring={scoring}
                />
              </TableCell>
              {COLUMNS.map(({ metric }) => (
                <TableCell key={metric} numeric>
                  <MetricCell group={group} metric={metric} isBase={isBase} />
                </TableCell>
              ))}
              <TableCell>
                <RowMenu
                  canBaseline={!isBase && on && countedOf(setup, variant).length > 0}
                  external={external}
                  onBaseline={() => actions.onBaseline(id)}
                  onEditRuns={() => actions.onEditRuns(id)}
                  onRemove={() => actions.onRemove(id)}
                />
              </TableCell>
            </TableRow>
          )
        })}
        {setup.deleted.map((group) => (
          <TableRow key={group.id}>
            <TableCell />
            <TableCell colSpan={SPAN - 1} className="whitespace-normal">
              <span className="inline-flex flex-wrap items-center gap-2">
                <StatusPill tone="crit">deleted</StatusPill>
                <Muted>{t('experiments.summaryTable.deletedRun')}</Muted>
                <Button
                  variant="secondary"
                  size="xs"
                  onClick={() => actions.onDropDeleted(group.id)}
                >
                  Remove
                </Button>
              </span>
            </TableCell>
          </TableRow>
        ))}
        <TableRow className="bg-panel-2 hover:bg-panel-2">
          <TableCell colSpan={SPAN} className="whitespace-normal">
            <div className="flex items-center justify-between gap-3">
              {candidates ? (
                <>
                  <span>
                    <Trans
                      i18nKey="experiments.summaryTable.candidates"
                      count={candidates}
                      components={{
                        taskset: <b className="break-all">{shortTasksetLabel(tasksetName)}</b>,
                        b: <b />,
                      }}
                    />{' '}
                    {room > 0
                      ? t('experiments.summaryTable.room', { count: room })
                      : t('experiments.summaryTable.full', { count: MAX_COMPARED })}
                  </span>
                  <Button size="sm" disabled={room <= 0} onClick={actions.onAddGroup}>
                    Add group
                  </Button>
                </>
              ) : (
                <Muted>
                  {candidates === null
                    ? t('experiments.summaryTable.searching')
                    : t('experiments.summaryTable.noCandidates', {
                        taskset: shortTasksetLabel(tasksetName),
                      })}
                </Muted>
              )}
            </div>
          </TableCell>
        </TableRow>
      </TableBody>
    </Table>
  )
}

function RunMeta({
  setup,
  variant,
  isBase,
  group,
}: {
  setup: CompareSetup
  variant: Variant
  isBase: boolean
  group: CompareGroup | null
}) {
  const { t } = useTranslation()
  const userLabel = useUserLabel()
  const excluded = setup.excluded[variant.id]?.length ?? 0
  const running = variant.repeats.filter(isLive).length
  // Counted apart from Edit runs exclusions, since the user cannot pick these.
  const dropped = droppedOf(variant).length
  const total = variant.repeats.length
  const rate = group?.success_rate
  const partial = rate && !group.withheld.length && rate.observed < rate.planned
  const badge = isBase ? (
    <Tag>Baseline</Tag>
  ) : group?.condition ? (
    <ConditionBadge condition={group.condition} />
  ) : null
  const observed = partial
    ? t('experiments.summaryTable.observed', { observed: rate.observed, planned: rate.planned })
    : null
  const name = setup.names[variant.id] ? variantLabelOf(variant.repeats[0]) : null
  const repeats = `${total - excluded}/${total} repeats${running ? ` · ${running} running` : ''}${dropped ? ` · ${dropped} not counted` : ''}`
  const runBy = variant.repeats[0].run_by
  // The whole line has a title, so the name stays plain text.
  const person = runBy ? userLabel(runBy, { short: true }) : null
  const parts = [
    name,
    repeats,
    observed ? (
      <span key="p" className="text-warn">
        {observed}
      </span>
    ) : null,
    person,
  ].filter((part) => part !== null)
  const whole = [
    name,
    repeats,
    dropped && t('experiments.summaryTable.droppedRepeats', { count: dropped }),
    observed && t('experiments.summaryTable.observedTip', { observed }),
    person,
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <>
      {badge}
      <span className={`${SUB} min-w-0 truncate`} title={whole}>
        {parts.map((part, index) => (
          <Fragment key={index}>
            {index > 0 && ' · '}
            {part}
          </Fragment>
        ))}
      </span>
    </>
  )
}

function SuccessCell({
  setup,
  variant,
  on,
  isBase,
  group,
  pending,
  calcOpen,
  onCalc,
  scoring,
}: {
  setup: CompareSetup
  variant: Variant
  on: boolean
  isBase: boolean
  group: CompareGroup | null
  pending: boolean
  calcOpen: boolean
  onCalc: () => void
  /** null for pass-rate compares */
  scoring: ScoreConfig | null
}) {
  const { t } = useTranslation()
  if (!countedOf(setup, variant).length)
    return <Muted className="font-sans">{variantStatusOf(variant)}</Muted>
  if (!group) return <Muted>{pending ? t('experiments.summaryTable.aggregating') : '–'}</Muted>
  const outside = !on && (
    <span className={`${SUB} ml-1.5 font-sans`} title={t('experiments.summaryTable.outsideTip')}>
      {t('experiments.summaryTable.outside')}
    </span>
  )
  if (group.withheld.length)
    return (
      <>
        <span
          className="font-sans text-xs text-warn"
          title={group.withheld.map((key) => WITHHELD_HINT[key]).join(' ')}
        >
          Withheld
        </span>
        {outside}
      </>
    )
  const rate = group.success_rate.value ?? null
  const delta = group.success_delta
  // limited has no interval, so the row omits it; the Success header tooltip explains why.
  const verdict = !isBase && delta?.verdict && delta.verdict !== 'limited' ? delta.verdict : null
  const interval = delta
    ? intervalOf(delta, scoring ? (value) => formatScoreDelta(scoring, value) : undefined)
    : null
  return (
    <>
      {rate === null ? '–' : scoring ? formatScore(scoring, rate) : pct(rate)}
      {group.runs.length > 1 && group.success_std !== null && group.success_std !== undefined && (
        <Muted>
          {' '}
          ±{' '}
          {scoring
            ? formatScoreSpread(scoring, group.success_std)
            : (group.success_std * 100).toFixed(1)}
        </Muted>
      )}
      {!isBase && delta?.value !== null && delta?.value !== undefined && (
        <PointsDelta
          value={delta.value}
          title={deltaWhy(scoring ? 'score' : 'success', delta.verdict)}
          scoring={scoring}
        />
      )}
      {verdict && (
        <Button
          variant={VERDICT_BUTTON[verdict]}
          size="xs"
          className="ml-1.5"
          aria-expanded={calcOpen}
          title={`${interval ? `${interval}. ` : ''}${VERDICT_HINT[verdict]} ${t(calcOpen ? 'experiments.summaryTable.closeCalc' : 'experiments.summaryTable.openCalc')}`}
          onClick={onCalc}
        >
          {VERDICT_LABEL[verdict]}
        </Button>
      )}
      {!isBase && delta?.scope_success != null && delta.scope_base_success != null && (
        // The delta drops tasks with no counted attempt in one group, so its scope can differ.
        <span className={`${SUB} ml-1.5 font-sans`} title={t('experiments.summaryTable.scopeTip')}>
          {t('experiments.summaryTable.scope', {
            count: delta.tasks,
            value: scoring ? formatScore(scoring, delta.scope_success) : pct(delta.scope_success),
            base: scoring
              ? formatScore(scoring, delta.scope_base_success)
              : pct(delta.scope_base_success),
          })}
        </span>
      )}
      {outside}
    </>
  )
}

function MetricCell({
  group,
  metric,
  isBase,
}: {
  group: CompareGroup | null
  metric: TrialMetric
  isBase: boolean
}) {
  const { t } = useTranslation()
  if (!group || group.withheld.length) return '–'
  const item = group.trial_metrics.find((entry) => entry.metric === metric)
  if (!item || item.value.value === null || item.value.value === undefined) {
    if (metric === 'llm_calls' && item && item.value.observed === 0)
      return (
        <Muted className="font-sans" title={t('experiments.summaryTable.callsNotRecorded')}>
          Not recorded
        </Muted>
      )
    return '–'
  }
  const delta = item.delta
  return (
    <>
      {METRIC_TEXT[metric].value(item.value.value)}
      {!isBase && delta?.value !== null && delta?.value !== undefined && (
        <MetricDelta metric={metric} value={delta.value} title={deltaWhy(metric, delta.verdict)} />
      )}
    </>
  )
}

function RowMenu({
  canBaseline,
  external,
  onBaseline,
  onEditRuns,
  onRemove,
}: {
  canBaseline: boolean
  external: boolean
  onBaseline: () => void
  onEditRuns: () => void
  onRemove: () => void
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="secondary" size="icon-sm" aria-label="Row actions" title="Row actions">
          <Ellipsis aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {canBaseline && <DropdownMenuItem onSelect={onBaseline}>Set as baseline</DropdownMenuItem>}
        <DropdownMenuItem onSelect={onEditRuns}>Edit runs</DropdownMenuItem>
        {external && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onSelect={onRemove}>
              Remove from comparison
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** Works the success rate delta out with this compare's values, under the table. */
function CalcBlock({
  result,
  group,
  base,
  name,
  baseName,
  scoring,
  method,
}: {
  result: CompareResult
  group: CompareGroup
  base: CompareGroup
  name: string
  baseName: string
  /** For continuous scores the formula is a score mean in that unit. */
  scoring: ScoreConfig | null
  method: string | null
}) {
  const { t } = useTranslation()
  const delta = group.success_delta
  if (!delta || delta.value === null || delta.value === undefined) return null
  if (!intervalOf(delta)) return null
  const index = result.groups.indexOf(group)
  const baseIndex = result.groups.indexOf(base)
  // When the server narrowed the delta to shared tasks, it sends their two rates for the formula.
  const narrowed = delta.scope_success != null && delta.scope_base_success != null
  const rateOf = (at: CompareGroup) =>
    (narrowed ? (at === group ? delta.scope_success : delta.scope_base_success) : null) ??
    at.success_rate.value ??
    0
  const rateText = (at: CompareGroup) =>
    scoring ? formatScore(scoring, rateOf(at)) : `${(rateOf(at) * 100).toFixed(1)}%`
  const deltaText = (value: number | null | undefined) =>
    scoring && value != null ? formatScoreDelta(scoring, value) : pointsOf(value)
  const value = (at: number, label: string) => {
    const totals = narrowed ? null : totalsOf(result, at)
    if (scoring) {
      const ratio = totals ? ` = ${formatScore(scoring, totals.points)} / ${totals.planned}` : ''
      return `${label} = (1/|T|) Σ r_t${ratio} = ${rateText(result.groups[at])}`
    }
    const ratio = totals ? ` = ${successPointsText(totals.points)} / ${totals.planned}` : ''
    return `${label} = (1/|T|) Σ s_t / n_t${ratio} = ${rateText(result.groups[at])}`
  }
  const symbol = scoring ? 'S' : 'p'
  const level = (delta.level ?? 0) * 100
  const rows: [term: string, detail: string, prose?: boolean][] = [
    [name, value(index, symbol)],
    [`${baseName} (Baseline)`, value(baseIndex, `${symbol}_base`)],
    [
      t('experiments.summaryTable.calcDelta'),
      `Δ = ${symbol} − ${symbol}_base = ${rateText(group)} − ${rateText(base)} = ${deltaText(delta.value)}`,
    ],
    [
      t('experiments.summaryTable.calcInterval', { level: level.toFixed(1) }),
      `[ Q_${((100 - level) / 200).toFixed(3)}(Δ*), Q_${(1 - (100 - level) / 200).toFixed(3)}(Δ*) ] = [ ${deltaText(delta.low)}, ${deltaText(delta.high)} ] · ${t('experiments.summaryTable.calcResamples', { count: result.resamples, resamples: result.resamples.toLocaleString('en-US') })}`,
      true,
    ],
  ]
  if (scoring) rows.push(['Score', scoreTipOf(scoring, method), true])
  if (delta.verdict)
    rows.push([
      t('experiments.summaryTable.calcVerdict'),
      `${VERDICT_LABEL[delta.verdict]}. ${VERDICT_HINT[delta.verdict]}`,
      true,
    ])
  return (
    <div className="px-4 py-3">
      <p className="mb-2 text-[13px] font-semibold">
        {t('experiments.summaryTable.calcTitle', {
          metric: scoring ? 'Score' : 'Success rate',
          name,
          base: baseName,
        })}
      </p>
      <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1.5">
        {rows.map(([term, detail, prose]) => (
          <Fragment key={term}>
            <dt className="text-xs text-muted-foreground">{term}</dt>
            <dd className={prose ? 'text-xs' : 'font-mono text-xs'}>{detail}</dd>
          </Fragment>
        ))}
      </dl>
      <p className={`${SUB} mt-2`}>
        {scoring
          ? t('experiments.summaryTable.scoreFormula')
          : t('experiments.summaryTable.successFormula')}
        {narrowed && t('experiments.summaryTable.narrowedFormula', { count: delta.tasks })}
      </p>
    </div>
  )
}

/**
 * Score and planned-attempt sums over shared tasks, given only when every task plans the same
 * attempts, since their ratio then always equals the mean rate.
 */
function totalsOf(result: CompareResult, index: number) {
  const cells = result.tasks
    .filter((row) => row.in_scope)
    .map((row) => row.cells[index])
    .filter((cell) => cell !== null)
  if (cells.length === 0 || new Set(cells.map((cell) => cell.planned)).size > 1) return null
  return {
    points: cells.reduce((sum, cell) => sum + cell.success_rate * cell.planned, 0),
    planned: cells.reduce((sum, cell) => sum + cell.planned, 0),
  }
}
