import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { CompareReport } from '@/api/queries/compareReports'
import { createQueryClient } from '@/app/queryClient'
import { AddGroupDialog } from '@/routes/experiments/compare/AddGroupDialog'
import { DeleteReportDialog } from '@/routes/experiments/compare/ReportDialog'

// Names typed by users go into translated sentences; braces in them must not be read as placeholders.
const BRACED = '{{title}} {{b}} {{taskset}}'

describe('translated sentences with a user-typed name (#1766)', () => {
  it('shows a report title with braces as typed in the delete dialog', () => {
    render(
      <QueryClientProvider client={createQueryClient()}>
        <DeleteReportDialog
          report={{ id: 'r1', title: BRACED } as CompareReport}
          onDeleted={() => {}}
          onClose={() => {}}
        />
      </QueryClientProvider>,
    )

    expect(screen.getByText(BRACED)).toBeInTheDocument()
  })

  it('shows a taskset name with braces as typed in Add group', () => {
    render(
      <AddGroupDialog
        tasksetName={BRACED}
        candidates={[]}
        experimentNames={new Map()}
        imported={[]}
        room={4}
        onSave={() => {}}
        onClose={() => {}}
      />,
    )

    expect(screen.getByText(BRACED)).toBeInTheDocument()
  })
})
