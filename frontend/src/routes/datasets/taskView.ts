import { useState } from 'react'

import type { DatasetTask, TaskStats } from '@/api/queries/catalog'
import { sortTasks, type TaskSort } from '@/routes/datasets/format'

/** Rows shown before folding; Select all takes rows beyond it too. */
export const FIRST_ROWS = 50

/**
 * Filtering and sorting of the Tasks tab, kept outside
 * the tab so ↑↓ in the task detail use the same order.
 */
export function useTaskView(tasks: DatasetTask[], stats: Map<string, TaskStats>) {
  const [difficulty, setDifficulty] = useState('all')
  const [category, setCategory] = useState('all')
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<TaskSort>('name')
  const [showAll, setShowAll] = useState(false)
  const needle = query.trim().toLowerCase()
  const filtered = sortTasks(
    tasks.filter(
      (t) =>
        (!needle ||
          t.name.toLowerCase().includes(needle) ||
          (t.category ?? '').toLowerCase().includes(needle)) &&
        (difficulty === 'all' || t.difficulty === difficulty) &&
        (category === 'all' || t.category === category),
    ),
    stats,
    sort,
  )
  const visible = showAll ? filtered : filtered.slice(0, FIRST_ROWS)
  return {
    difficulty,
    setDifficulty,
    category,
    setCategory,
    query,
    setQuery,
    sort,
    setSort,
    showAll,
    setShowAll,
    filtered,
    visible,
  }
}

export type TaskView = ReturnType<typeof useTaskView>
