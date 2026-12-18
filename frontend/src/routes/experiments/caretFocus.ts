/**
 * Put only the caret in the first input when a Dialog opens.
 * Radix's default focus selects all of its text, so the first keystroke would erase the name.
 */
export function focusFirstFieldCaret(event: Event) {
  event.preventDefault()
  const field = (event.currentTarget as HTMLElement).querySelector<
    HTMLInputElement | HTMLTextAreaElement
  >('input:not([type=hidden], [type=checkbox], [type=radio]), textarea')
  if (!field) return
  field.focus()
  field.setSelectionRange(field.value.length, field.value.length)
}
