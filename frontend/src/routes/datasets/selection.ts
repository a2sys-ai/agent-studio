/** Task an admin picked on the Tasks tab; kept while moving between datasets. */
export type Pick = { dataset: string; version: string; task: string }

export const pickKey = (p: Pick) => `${p.dataset}\n${p.version}\n${p.task}`

/** Group by dataset version; Create taskset opens only when there is one group. */
export function pickGroups(picks: Map<string, Pick>) {
  const groups = new Map<string, Pick[]>()
  for (const p of picks.values()) {
    const key = `${p.dataset}\n${p.version}`
    groups.set(key, [...(groups.get(key) ?? []), p])
  }
  return [...groups.values()]
}
