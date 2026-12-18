import { useState, type ReactNode } from 'react'

import { UserName } from '@/components/UserName'
import { EditorsField, type Editor } from '@/components/access/EditorsField'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Segmented, SegmentedItem } from '@/components/ui/segmented'
import { DISABLED_REASON } from '@/lib/access'

export type Visibility = 'private' | 'public'

const LABEL: Record<Visibility, string> = { private: 'Private', public: 'Public' }

export type AccessHints = {
  /** Word that fills "Make this ___ private?" in the confirm dialog title. */
  noun: string
  private: string
  public: string
  editors: string
}

type Saving = { pending: boolean; error?: string; reset: () => void }

/** Card on the Access tab, shared by Agents and Workflows. */
export function AccessCard({
  subject,
  manage,
  hints,
  visibility,
  editors,
  onVisibility,
  onEditors,
  privateWarning,
  blockedReason,
  ownerAction,
}: {
  subject: { owner_email: string; visibility: Visibility; editors: Editor[] }
  manage: boolean
  hints: AccessHints
  visibility: Saving
  editors: Saving
  onVisibility: (next: Visibility) => void
  onEditors: (emails: string[]) => void
  /**
   * Warning in the confirm dialog when switching to Private; defaults to the Private description.
   */
  privateWarning?: string | null
  /**
   * Why the access cannot change right now, such as an
   * unsaved draft or archived item; disables the controls.
   */
  blockedReason?: string
  /** Action next to the Owner row (Transfer ownership). */
  ownerAction?: ReactNode
}) {
  const [confirming, setConfirming] = useState<Visibility | null>(null)
  const editable = manage && !blockedReason
  let note: ReactNode = null
  if (!manage) note = DISABLED_REASON.manage_access
  else if (blockedReason) note = blockedReason

  return (
    <div className="grid gap-5 rounded-xl border bg-card p-5">
      <Field>
        <FieldLabel id="access-label">Access</FieldLabel>
        {manage ? (
          <div className="flex items-center gap-3">
            <Segmented
              aria-labelledby="access-label"
              value={subject.visibility}
              disabled={!editable || visibility.pending}
              onValueChange={(next) => {
                if (next === subject.visibility) return
                visibility.reset()
                setConfirming(next as Visibility)
              }}
            >
              <SegmentedItem value="private">Private</SegmentedItem>
              <SegmentedItem value="public">Public</SegmentedItem>
            </Segmented>
            {visibility.pending && (
              <span role="status" className="text-xs text-muted-foreground">
                Saving…
              </span>
            )}
          </div>
        ) : (
          <p className="text-sm font-medium">{LABEL[subject.visibility]}</p>
        )}
        {visibility.error && (
          <p role="alert" className="text-sm text-crit">
            {visibility.error}
          </p>
        )}
        <FieldDescription>{hints[subject.visibility]}</FieldDescription>
      </Field>
      <Field>
        <FieldLabel>Owner</FieldLabel>
        <div className="flex flex-wrap items-center gap-2">
          <p className="font-mono text-sm">
            <UserName email={subject.owner_email} />
          </p>
          {ownerAction}
        </div>
      </Field>
      <EditorsField
        editors={subject.editors}
        ownerEmail={subject.owner_email}
        manage={editable}
        hint={hints.editors}
        pending={editors.pending}
        error={editors.error}
        onSave={onEditors}
        onInput={editors.reset}
      />
      {note && <p className="text-xs text-muted-foreground">{note}</p>}
      <Dialog open={confirming !== null} onOpenChange={(next) => !next && setConfirming(null)}>
        <DialogContent className="grid gap-4 p-5">
          {confirming && (
            <>
              <DialogHeader>
                <DialogTitle>
                  Make this {hints.noun} {confirming}?
                </DialogTitle>
                <DialogDescription>
                  {(confirming === 'private' && privateWarning) || hints[confirming]}
                </DialogDescription>
              </DialogHeader>
              <DialogFooter>
                <Button variant="secondary" onClick={() => setConfirming(null)}>
                  Cancel
                </Button>
                <Button
                  onClick={() => {
                    setConfirming(null)
                    onVisibility(confirming)
                  }}
                >
                  Make {confirming}
                </Button>
              </DialogFooter>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  )
}
