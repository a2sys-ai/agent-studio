import { useTranslation } from 'react-i18next'

import type { CompareResult } from '@/api/queries/insights'
import type { RunSummary } from '@/api/queries/runs'
import { Empty, EmptyTitle } from '@/components/ui/empty'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { H2 } from '@/routes/experiments/compare/parts'
import { SUB } from '@/routes/experiments/compare/labels'
import { groupNameOf, type CompareSetup } from '@/routes/experiments/compare/selection'
import { continuousScoringOf, formatScore } from '@/routes/runs/scoring'
import { pct, type Variant } from '@/routes/experiments/stats'
import { agentNameOf } from '@/routes/runs/format'

function refOf(run: RunSummary) {
  const sha = run.agent_git_sha ? ` @ ${run.agent_git_sha.slice(0, 7)}` : ''
  return `${agentNameOf(run)} · ${run.agent_ref}${sha}`
}

/** Group success rates by model and Agent ref. */
export function MatrixTab({
  setup,
  compared,
  result,
}: {
  setup: CompareSetup
  compared: Variant[]
  result: CompareResult | undefined
}) {
  const { t } = useTranslation()
  if (compared.length === 0)
    return (
      <>
        <H2 title="Model × Agent ref" />
        <Empty>
          <EmptyTitle>{t('experiments.compare.pickInSummary')}</EmptyTitle>
        </Empty>
      </>
    )
  const scoring = continuousScoringOf(compared.flatMap((variant) => variant.repeats))
  const ready = result?.groups.length === compared.length ? result : undefined
  const models = [...new Set(compared.map((v) => v.repeats[0].model))]
  const refs = [...new Set(compared.map((v) => refOf(v.repeats[0])))]
  return (
    <>
      <H2 title="Model × Agent ref" small={`${compared.length} runs`} />
      <p className={`${SUB} mb-2`}>{t('experiments.matrixTab.description')}</p>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Model \ Agent ref</TableHead>
            {refs.map((ref) => (
              <TableHead key={ref} className="min-w-[200px] whitespace-normal">
                {ref}
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {models.map((model) => (
            <TableRow key={model}>
              <TableCell className="min-w-[120px] py-2.5 align-top font-mono text-xs [overflow-wrap:anywhere] whitespace-normal">
                {model}
              </TableCell>
              {refs.map((ref) => {
                const here = compared
                  .map((variant, index) => ({ variant, index }))
                  .filter(
                    ({ variant }) =>
                      variant.repeats[0].model === model && refOf(variant.repeats[0]) === ref,
                  )
                return (
                  <TableCell key={ref} className="py-2.5 align-top whitespace-normal">
                    {here.length ? (
                      here.map(({ variant, index }) => {
                        const group = ready?.groups[index]
                        const rate = group?.success_rate
                        return (
                          <div key={variant.id}>
                            <b className="text-[15px]">
                              {rate?.value === null || rate?.value === undefined
                                ? '–'
                                : scoring
                                  ? formatScore(scoring, rate.value)
                                  : pct(rate.value)}
                            </b>{' '}
                            <span className={SUB}>
                              {groupNameOf(setup, variant)} · {group?.runs.length ?? '–'} repeats
                              {rate
                                ? t('experiments.matrixTab.observed', {
                                    observed: rate.observed,
                                    planned: rate.planned,
                                  })
                                : ''}
                            </span>
                          </div>
                        )
                      })
                    ) : (
                      <span className={SUB}>{t('experiments.matrixTab.noRuns')}</span>
                    )}
                  </TableCell>
                )
              })}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </>
  )
}
