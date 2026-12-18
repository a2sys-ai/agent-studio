import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

export type Crumb = { to: string; label: string; suffix?: string }

type Published = { owner: symbol; crumbs: Crumb[] } | null

type CrumbsContextValue = {
  current: Crumb[] | null
  publish: (owner: symbol, crumbs: Crumb[]) => void
  clear: (owner: symbol) => void
}

const CrumbsContext = createContext<CrumbsContextValue | null>(null)

export function CrumbsProvider({ children }: { children: ReactNode }) {
  const [published, setPublished] = useState<Published>(null)
  const publish = useCallback(
    (owner: symbol, crumbs: Crumb[]) => setPublished({ owner, crumbs }),
    [],
  )
  const clear = useCallback(
    (owner: symbol) => setPublished((prev) => (prev?.owner === owner ? null : prev)),
    [],
  )
  const value = useMemo(
    () => ({ current: published?.crumbs ?? null, publish, clear }),
    [published, publish, clear],
  )
  return <CrumbsContext.Provider value={value}>{children}</CrumbsContext.Provider>
}

/** Lift parent crumbs into the top bar; does nothing outside the Provider. */
export function useTopbarCrumbs(crumbs: Crumb[]) {
  const ctx = useContext(CrumbsContext)
  const owner = useRef(Symbol('crumbs'))
  const publish = ctx?.publish
  const clear = ctx?.clear
  const key = JSON.stringify(crumbs)
  useEffect(() => {
    if (!publish || !clear) return
    const id = owner.current
    publish(id, JSON.parse(key) as Crumb[])
    return () => clear(id)
  }, [key, publish, clear])
}

export function useCurrentCrumbs(): Crumb[] | null {
  return useContext(CrumbsContext)?.current ?? null
}
