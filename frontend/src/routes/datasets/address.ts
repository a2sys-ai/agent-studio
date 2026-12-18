import { useSearchParams } from 'react-router'

import type { DatasetTab } from '@/routes/datasets/format'

const TABS: DatasetTab[] = ['about', 'tasks', 'tasksets', 'usage', 'manage']

/** The picked dataset, tab and taskset live in the URL, so a reload opens the same view. */
export function useDatasetsAddress() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab')
  return {
    dataset: params.get('dataset') ?? '',
    version: params.get('version') ?? '',
    tab: (TABS.includes(tab as DatasetTab) ? tab : 'about') as DatasetTab,
    taskset: params.get('taskset') ?? '',
    openList: () => setParams({}),
    openDataset: (dataset: string, version: string, tab: DatasetTab = 'about') =>
      setParams(tab === 'about' ? { dataset, version } : { dataset, version, tab }),
    openTab: (next: DatasetTab) =>
      setParams(
        (current) => {
          const out = new URLSearchParams(current)
          if (next === 'about') out.delete('tab')
          else out.set('tab', next)
          return out
        },
        { replace: true },
      ),
    openTaskSet: (id: string) => setParams({ taskset: id }),
  }
}
