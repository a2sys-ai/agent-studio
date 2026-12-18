import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

export async function chooseOption(label: string, option: string | RegExp) {
  await userEvent.click(screen.getByRole('combobox', { name: label }))
  await userEvent.click(await screen.findByRole('option', { name: option }))
}

export async function optionNames(label: string): Promise<string[]> {
  await userEvent.click(screen.getByRole('combobox', { name: label }))
  const names = within(await screen.findByRole('listbox'))
    .getAllByRole('option')
    .map((o) => o.textContent ?? '')
  await userEvent.keyboard('{Escape}')
  return names
}
