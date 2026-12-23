import type { RunDetail } from '@/api/queries/runs'

/**
 * One run. The screen uses more than twenty fields, so tests do not rewrite them each time.
 *
 * Built with the detail schema, a superset of the list schema, so it also serves list stubs.
 */
export function makeRun(overrides: Partial<RunDetail> & { run_id: string }): RunDetail {
  const run: RunDetail = {
    id: `id-${overrides.run_id}`,
    run_name: null,
    kind: 'benchmark',
    key_source: 'user',
    rollout_id: null,
    tags: [],
    batch_id: null,
    group_name: null,
    variant_id: `variant-${overrides.run_id}`,
    experiment_id: 'experiment-1',
    agent_id: null,
    agent_name: null,
    // Comes from the registered Agent. Unlinked runs are null, so the screen shows no
    // per-runtime guidance.
    agent_runtime: null,
    agent: 'agent-prototype',
    agent_ref: 'main',
    agent_git_sha: null,
    config: null,
    config_sha: null,
    provider: null,
    model: 'solar-open2',
    benchmark: 'agent_hackathon_easy',
    subset: 'all',
    task_set_id: null,
    task_set_name: null,
    task_names: null,
    n_concurrent_trials: null,
    agent_log_level: null,
    harness_selection: null,
    config_specs: null,
    agent_options: null,
    harbor_version: null,
    timeout_multiplier: null,
    verifier_model: null,
    runner_exit_reason: null,
    status: 'completed',
    resolved: 6,
    done: 10,
    // A dataset scored by pass rate. Runs scored by mean reward override both together.
    reward_sum: null,
    mean_scored: false,
    // Score config of a dataset not in the table (`ACCURACY`); the screen picks the Success rate
    // view.
    scoring: {
      metric: 'accuracy',
      reward_min: 0,
      reward_max: 1,
      pass_threshold: 1,
      bar_max: 1,
      unit: 'pct',
    },
    scoring_method: null,
    cost_usd: 0,
    tokens_input: null,
    tokens_output: null,
    tokens_reasoning: null,
    tokens_cached: null,
    tool_calls: null,
    compactions: null,
    llm_calls_recorded: true,
    run_by: 'user@example.com',
    cluster: 'in-cluster',
    started_at: '2026-07-29T16:51:57',
    finished_at: '2026-07-29T17:56:27',
    source_uri: null,
    created_at: '2026-08-04T00:00:00',
    task_count: null,
    task_digest: null,
    ...overrides,
  }
  // The server derives this from the length of task_names (task_count in tables/run.py); the
  // fixture does the same.
  return { ...run, task_count: overrides.task_count ?? run.task_names?.length ?? null }
}

/**
 * `count` repeats of one Run (same `variant_id`) in creation order. Names follow the server's
 * `_repeat_name`, adding ` · #k` when there are two or more repeats. `run_id` and `created_at`
 * differ per repeat.
 */
export function makeRepeats(
  count: number,
  overrides: Partial<RunDetail> & { run_id: string },
): RunDetail[] {
  const name = overrides.run_name ?? null
  return Array.from({ length: count }, (_, index) => {
    const k = index + 1
    const day = String(k).padStart(2, '0')
    return makeRun({
      ...overrides,
      run_id: `${overrides.run_id}-${k}`,
      id: `id-${overrides.run_id}-${k}`,
      variant_id: overrides.variant_id ?? `variant-${overrides.run_id}`,
      run_name: name !== null && count > 1 ? `${name} · #${k}` : name,
      created_at: `2026-08-${day}T00:00:00`,
      started_at: `2026-08-${day}T01:00:00`,
    })
  })
}
