import { useState } from 'react'

import { useMe } from '@/api/queries/auth'
import { isAdmin } from '@/lib/access'
import { useDatasetsAddress } from '@/routes/datasets/address'
import { DatasetDetail } from '@/routes/datasets/DatasetDetail'
import { DatasetList } from '@/routes/datasets/DatasetList'
import type { Pick } from '@/routes/datasets/selection'
import { TaskSetPage } from '@/routes/datasets/TaskSetPage'

/**
 * Find datasets for experiments and pick tasksets; list, detail and taskset page share one URL.
 * The management view is open to admins.
 */
export function DatasetsPage() {
  const { data: me } = useMe()
  const admin = isAdmin(me)
  const address = useDatasetsAddress()
  // Picked tasks and the result message persist while moving between dataset and taskset pages.
  const [picks, setPicks] = useState<Map<string, Pick>>(() => new Map())
  const [flash, setFlash] = useState('')

  if (address.taskset)
    return (
      <TaskSetPage
        key={address.taskset}
        id={address.taskset}
        admin={admin}
        flash={flash}
        setFlash={setFlash}
        onTaskSet={address.openTaskSet}
        onDeleted={(dataset, version) => address.openDataset(dataset, version, 'tasksets')}
      />
    )
  if (address.dataset)
    return (
      <DatasetDetail
        key={`${address.dataset} ${address.version}`}
        admin={admin}
        name={address.dataset}
        version={address.version}
        tab={address.tab === 'manage' && !admin ? 'about' : address.tab}
        picks={picks}
        setPicks={setPicks}
        flash={flash}
        setFlash={setFlash}
        onTab={address.openTab}
        onDataset={address.openDataset}
        onTaskSet={address.openTaskSet}
      />
    )
  return (
    <DatasetList
      admin={admin}
      onOpen={(dataset) => {
        setFlash('')
        address.openDataset(dataset.name, dataset.version)
      }}
    />
  )
}
