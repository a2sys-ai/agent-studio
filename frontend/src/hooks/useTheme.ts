import { useCallback, useSyncExternalStore } from 'react'

export type Theme = 'light' | 'dark'

const STORAGE_KEY = 'studio-theme'
const DARK_QUERY = '(prefers-color-scheme: dark)'

/** The app must load even in browsers that block storage; remembering the theme matters less. */
function readStored(): Theme | null {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    return stored === 'light' || stored === 'dark' ? stored : null
  } catch {
    return null
  }
}

function store(theme: Theme) {
  try {
    localStorage.setItem(STORAGE_KEY, theme)
  } catch {
    // Ignore; the next visit follows the OS setting again.
  }
}

// jsdom has no matchMedia.
function osTheme(): Theme {
  return window.matchMedia?.(DARK_QUERY).matches ? 'dark' : 'light'
}

let current: Theme | null = null
const listeners = new Set<() => void>()

function getTheme(): Theme {
  current ??= readStored() ?? osTheme()
  return current
}

function apply(theme: Theme) {
  current = theme
  // The @custom-variant dark in globals.css looks for this class.
  document.documentElement.classList.toggle('dark', theme === 'dark')
  listeners.forEach((listener) => listener())
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  const query = window.matchMedia?.(DARK_QUERY)
  // Follow OS changes only while nothing is stored.
  const onOsChange = () => {
    if (readStored() === null) apply(osTheme())
  }
  query?.addEventListener('change', onOsChange)
  document.documentElement.classList.toggle('dark', getTheme() === 'dark')
  return () => {
    listeners.delete(listener)
    query?.removeEventListener('change', onOsChange)
  }
}

/** Lets tests reset the module state. */
export function resetThemeStore() {
  current = null
}

export function useTheme() {
  const theme = useSyncExternalStore(subscribe, getTheme)

  // Store only when the user switches; storing the first
  // visit's OS setting would ignore later OS changes.
  const toggle = useCallback(() => {
    const next = getTheme() === 'dark' ? 'light' : 'dark'
    store(next)
    apply(next)
  }, [])

  return { theme, toggle }
}
