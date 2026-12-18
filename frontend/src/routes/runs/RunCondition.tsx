import { runtimeOf, useAgent, useCommitMessages, useRuntimes } from '@/api/queries/agents'
import type { RunDetail } from '@/api/queries/runs'
import { UserName } from '@/components/UserName'
import { KeyValue, KeyValueRow } from '@/components/ui/key-value'
import { Tag } from '@/components/ui/tag'
import {
  modelShortOf,
  personOf,
  runtimeKindOf,
  startedOf,
  versionOf,
} from '@/routes/experiments/stats'
import { Fold } from '@/routes/runs/components/Fold'
import { agentNameOf, agentOptionsText, taskTotalOf } from '@/routes/runs/format'

const sub = 'text-xs text-muted-foreground'
const mono = 'font-mono text-xs text-muted-foreground'

/** Conditions of a Run; repeats share them, so the first repeat's record is read. */
export function RunCondition({ run, tasksetName }: { run: RunDetail; tasksetName: string }) {
  const { data: agent } = useAgent(run.experiment_id, run.agent_id ?? '')
  const { data: runtimes } = useRuntimes()
  const runtime = runtimeOf(runtimes, run.agent_runtime)
  const agentSdk = runtime?.takes_log_level ?? false
  const harness = agentSdk ? (run.harness_selection ? 'custom' : 'All on') : null
  const name = agentNameOf(run)
  const version = versionOf(run)
  const messages = useCommitMessages(agent ? [agent] : [])
  const message = run.agent_git_sha ? messages.get(run.agent_git_sha) : undefined
  const options = run.agent_options ? agentOptionsText(run.agent_options) : ''

  const summary = [
    <span key="agent">
      <b>{name}</b>
      {version && ` @ ${version}`}
    </span>,
    run.agent_runtime,
    modelShortOf(run.model),
    tasksetName,
    harness && `harness ${harness}`,
    options && `options ${options}`,
    run.n_concurrent_trials != null && `${run.n_concurrent_trials} concurrent`,
    run.tags.length > 0 && `tags ${run.tags.join(', ')}`,
  ].filter(Boolean)

  return (
    <Fold
      className="rounded-lg"
      title={<span className="font-semibold">Condition</span>}
      summary={
        <span title={[`${name}${version ? ` @ ${version}` : ''}`, ...summary.slice(1)].join(' · ')}>
          {summary.map((part, index) => (
            <span key={index}>
              {index > 0 && ' · '}
              {part}
            </span>
          ))}
        </span>
      }
    >
      <KeyValue>
        <KeyValueRow label="Agent">
          <b>{name}</b> {agent && <span className={sub}>{personOf(agent.creator)}</span>}
        </KeyValueRow>
        <KeyValueRow label="Runtime">
          {run.agent_runtime} {runtime && <span className={sub}>{runtimeKindOf(runtime)}</span>}
        </KeyValueRow>
        {agent?.repo ? (
          <>
            <KeyValueRow label="Source">
              <span className={mono}>
                {agent.repo}@{agent.branch}
                {agent.entry_file && ` · ${agent.entry_file}`}
              </span>
            </KeyValueRow>
            <KeyValueRow label="Commit">
              <span className={mono}>{version ?? '—'}</span>
              {message && <span className={sub}> {message}</span>}
            </KeyValueRow>
          </>
        ) : (
          <KeyValueRow label="Version">
            <span className={mono}>{run.agent_ref || '—'}</span>
          </KeyValueRow>
        )}
        <KeyValueRow label="Model">
          <span className={mono}>{run.model}</span>
        </KeyValueRow>
        <KeyValueRow label="Taskset" className="break-all">
          {tasksetName}{' '}
          <span className={sub}>
            {taskTotalOf(run)} tasks · {run.benchmark}
          </span>
        </KeyValueRow>
        {harness && <KeyValueRow label="Harness">{harness}</KeyValueRow>}
        {agentSdk && (
          <KeyValueRow label="Log level">{run.agent_log_level ?? 'default'}</KeyValueRow>
        )}
        {(options || agentSdk || (runtime?.options.length ?? 0) > 0) && (
          <KeyValueRow label="Agent options">
            {options ? <span className={mono}>{options}</span> : 'default'}
          </KeyValueRow>
        )}
        <KeyValueRow label="Concurrent trials">
          <span className={mono}>{run.n_concurrent_trials ?? '—'}</span>
        </KeyValueRow>
        <KeyValueRow label="Timeout multiplier">
          <span className={mono}>
            {run.timeout_multiplier == null ? '—' : `×${run.timeout_multiplier}`}
          </span>
        </KeyValueRow>
        <KeyValueRow label="Run by">
          {run.run_by ? <UserName email={run.run_by} short /> : '—'}{' '}
          <time className={mono}>{startedOf(run)}</time>
        </KeyValueRow>
        {run.tags.length > 0 && (
          <KeyValueRow label="Tags">
            <span className="inline-flex flex-wrap gap-1">
              {run.tags.map((tag) => (
                <Tag key={tag}>{tag}</Tag>
              ))}
            </span>
          </KeyValueRow>
        )}
      </KeyValue>
    </Fold>
  )
}
