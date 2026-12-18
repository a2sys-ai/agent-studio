import { useTranslation } from 'react-i18next'

import { conditionOf, useCompareConditions } from '@/api/queries/insights'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tag } from '@/components/ui/tag'
import { cn } from '@/lib/utils'
import { ConditionBadge, H2, Muted } from '@/routes/experiments/compare/parts'
import { SUB } from '@/routes/experiments/compare/labels'
import { countedOf, groupNameOf, type CompareSetup } from '@/routes/experiments/compare/selection'
import type { Variant } from '@/routes/experiments/stats'
import { FIELD_LABEL } from '@/routes/insights/compare/format'
import { agentOptionsText, harnessSelectionParts } from '@/routes/runs/format'

/** Every Summary Run is a column, checked or not. */
export function ConditionsTab({
  setup,
  columns,
  base,
}: {
  setup: CompareSetup
  columns: Variant[]
  base: Variant | null
}) {
  const { t } = useTranslation()
  // Same repeats as the compare request (`requestOf`), so checked columns match the Summary.
  const groups = columns.map((variant) => {
    const counted = countedOf(setup, variant)
    return (counted.length ? counted : variant.repeats).map((run) => run.id)
  })
  const baseIndex = base ? columns.indexOf(base) : -1
  const { data } = useCompareConditions(groups, baseIndex < 0 ? null : baseIndex)
  if (columns.length === 0) return null
  const ready = data?.axes.length === columns.length ? data : undefined
  return (
    <>
      <H2 title="Conditions" small={`${columns.length} runs`} />
      <p className={`${SUB} mb-2`}>{t('experiments.conditionsTab.description')}</p>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="whitespace-normal">Condition</TableHead>
            {columns.map((variant) => (
              <TableHead key={variant.id} className="min-w-[180px] whitespace-normal">
                <span
                  className={cn(
                    'inline-flex flex-wrap items-center gap-1',
                    variant === base && 'text-primary',
                  )}
                >
                  {groupNameOf(setup, variant)}
                  {variant === base && <Tag>Baseline</Tag>}
                </span>
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow>
            <TableCell className="whitespace-normal">
              <Muted>{t('experiments.conditionsTab.differsRow')}</Muted>
            </TableCell>
            {columns.map((variant, index) => {
              const statuses = ready?.axes[index]
              const condition = statuses ? conditionOf(statuses) : null
              return (
                <TableCell key={variant.id}>
                  {variant === base ? (
                    <span className="text-xs text-primary">Baseline</span>
                  ) : condition ? (
                    <ConditionBadge condition={condition} />
                  ) : null}
                </TableCell>
              )
            })}
          </TableRow>
          {[...(ready?.conditions ?? [])].sort(byRowOrder).map((field) => {
            const values = field.values.map((list) =>
              list.length ? list.map((value) => conditionText(field.name, value)).join(', ') : '—',
            )
            const differs = new Set(values).size > 1
            return (
              <TableRow key={field.name} className={cn(differs && 'bg-warn-weak')}>
                <TableCell className="min-w-20 align-top whitespace-normal">
                  <Muted>
                    {FIELD_LABEL[field.name] ?? field.name}
                    {field.axis === null && (
                      <>
                        <br />
                        <span className="text-[10.5px]">
                          {t('experiments.conditionsTab.notJudged')}
                        </span>
                      </>
                    )}
                  </Muted>
                </TableCell>
                {values.map((value, index) => (
                  <TableCell
                    key={index}
                    className="align-top font-mono text-xs [overflow-wrap:anywhere] whitespace-pre-line"
                  >
                    {value}
                    {field.name === 'agent' && columns[index]?.repeats[0].agent_runtime && (
                      <span className="block text-muted-foreground">
                        {columns[index].repeats[0].agent_runtime}
                      </span>
                    )}
                  </TableCell>
                ))}
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
    </>
  )
}

/** Fields not listed go last. */
const ROW_ORDER = [
  'provider',
  'model',
  'agent',
  'agent_ref',
  'agent_git_sha',
  'harness_selection',
  'config_specs',
  'agent_options',
  'harbor_version',
  'config',
  'agent_log_level',
  'config_sha',
  'timeout_multiplier',
  'n_concurrent_trials',
]

function byRowOrder(a: { name: string }, b: { name: string }) {
  const rank = (name: string) =>
    ROW_ORDER.includes(name) ? ROW_ORDER.indexOf(name) : ROW_ORDER.length
  return rank(a.name) - rank(b.name)
}

/** The server sends Run column values as text (`_condition_value` in `services/compare.py`). */
function conditionText(name: string, value: string | null) {
  // A Run that recorded no timeout multiplier ran with the default of 1.
  if (name === 'timeout_multiplier') return `×${value ?? 1}`
  if (value === null) return '—'
  if (name === 'agent_git_sha') return value.slice(0, 7)
  if (name === 'agent_log_level') return value.charAt(0).toUpperCase() + value.slice(1)
  if (name === 'config_specs' && value === 'default') return 'Default'
  if (name === 'agent_options') {
    if (value === 'default') return 'Default'
    return agentOptionsText(JSON.parse(value) as Record<string, unknown>)
  }
  if (name === 'harness_selection') {
    if (value === 'default') return 'All on'
    return harnessSelectionParts(JSON.parse(value) as Record<string, string[] | null>).join('\n')
  }
  return value
}
