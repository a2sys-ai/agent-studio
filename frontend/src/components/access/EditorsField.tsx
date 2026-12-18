import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import type { components } from '@/api/generated'
import type { UserMatch } from '@/api/queries/users'
import { UserName } from '@/components/UserName'
import { UserSearch } from '@/components/access/UserSearch'
import { Button } from '@/components/ui/button'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { monthDayTime } from '@/routes/workflows/format'

export type Editor = components['schemas']['EditorRead']

/** Same as the server limit `MAX_EDITORS` in `services/access.py`. */
export const MAX_EDITORS = 50
const FILTER_FROM = 10

/**
 * Editors list and user search. Each change sends the whole list to `onSave`.
 * Without `manage`, only the list is shown.
 */
export function EditorsField({
  editors,
  ownerEmail,
  manage,
  hint,
  pending,
  error,
  onSave,
  onInput,
}: {
  editors: Editor[]
  ownerEmail: string
  manage: boolean
  hint: string
  pending: boolean
  error?: string
  onSave: (emails: string[]) => void
  onInput: () => void
}) {
  const { t } = useTranslation()
  const [filter, setFilter] = useState('')
  const [removing, setRemoving] = useState<string | null>(null)
  const emails = editors.map((editor) => editor.email)
  const full = editors.length >= MAX_EDITORS

  const blocked = (user: UserMatch): string | null => {
    if (user.email === ownerEmail) return t('common.editorsField.blockedOwner')
    if (emails.includes(user.email)) return t('common.editorsField.blockedAdded')
    if (user.role === 'viewer') return t('common.editorsField.blockedViewer')
    return null
  }
  const needle = filter.trim().toLowerCase()
  const rows = editors.filter(
    (editor) =>
      !needle || editor.email.includes(needle) || editor.name.toLowerCase().includes(needle),
  )
  const shownError = full ? t('common.editorsField.full') : error

  return (
    <Field>
      <FieldLabel>Editors</FieldLabel>
      <div className="grid gap-3">
        {manage && (
          <UserSearch
            label="Add editor"
            disabled={pending || full}
            invalid={!!error}
            describedBy={shownError ? 'editors-error' : undefined}
            blocked={blocked}
            onPick={(user) => onSave([...emails, user.email])}
            onInput={onInput}
          />
        )}
        {manage && shownError && (
          <p id="editors-error" role={error ? 'alert' : undefined} className="text-sm text-crit">
            {shownError}
          </p>
        )}
        {editors.length === 0 ? (
          <Empty size="sm" className="rounded-lg border py-6">
            <EmptyTitle>No editors yet</EmptyTitle>
            <EmptyDescription>
              {manage ? t('common.editorsField.emptyManage') : t('common.editorsField.emptyView')}
            </EmptyDescription>
          </Empty>
        ) : (
          <>
            {editors.length > FILTER_FROM && (
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs text-muted-foreground">
                  {needle ? `${rows.length} of ${editors.length}` : editors.length} editors ·{' '}
                  {t('common.editorsField.limit', { max: MAX_EDITORS })}
                </span>
                <Input
                  className="w-56"
                  aria-label="Filter editors"
                  placeholder="Filter editors"
                  value={filter}
                  onChange={(event) => setFilter(event.target.value)}
                />
              </div>
            )}
            {rows.length === 0 ? (
              <Empty size="sm" className="rounded-lg border py-6">
                <EmptyTitle>No matching editors</EmptyTitle>
                <EmptyDescription>{t('common.editorsField.noMatch')}</EmptyDescription>
              </Empty>
            ) : (
              <Table aria-label="Editors">
                <TableHeader>
                  <TableRow>
                    <TableHead>Name</TableHead>
                    <TableHead>Account</TableHead>
                    <TableHead>Added</TableHead>
                    {manage && <TableHead />}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {rows.map((editor) => (
                    <TableRow key={editor.email}>
                      <TableCell>{editor.name || '—'}</TableCell>
                      <TableCell className="font-mono">
                        <UserName email={editor.email} />
                      </TableCell>
                      <TableCell className="text-muted-foreground">
                        {monthDayTime(editor.added_at)}
                      </TableCell>
                      {manage && (
                        <TableCell className="text-right">
                          {removing === editor.email ? (
                            <span className="inline-flex items-center gap-1.5">
                              <span className="text-xs text-muted-foreground">Remove?</span>
                              <Button
                                variant="destructive"
                                size="xs"
                                aria-label={`Confirm remove ${editor.email}`}
                                onClick={() => {
                                  setRemoving(null)
                                  onSave(emails.filter((email) => email !== editor.email))
                                }}
                              >
                                Remove
                              </Button>
                              <Button variant="ghost" size="xs" onClick={() => setRemoving(null)}>
                                Cancel
                              </Button>
                            </span>
                          ) : (
                            <Button
                              variant="ghost"
                              size="xs"
                              aria-label={`Remove ${editor.email}`}
                              disabled={pending}
                              onClick={() => setRemoving(editor.email)}
                            >
                              Remove
                            </Button>
                          )}
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </>
        )}
      </div>
      <FieldDescription>{hint}</FieldDescription>
    </Field>
  )
}
