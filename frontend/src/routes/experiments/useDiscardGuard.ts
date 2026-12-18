import { useState } from 'react'

/**
 * Route Escape, outside clicks and Cancel through `requestClose`;
 * draw `DiscardFooter` in the footer while `asking`.
 */
export function useDiscardGuard(dirty: boolean, onClose: () => void) {
  const [asking, setAsking] = useState(false)
  return {
    asking,
    requestClose: () => (dirty ? setAsking(true) : onClose()),
    keepEditing: () => setAsking(false),
  }
}
