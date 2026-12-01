import { createContext, useCallback, useContext, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { rememberedBusiness, rememberBusiness, useAuth } from './useAuth'
import type { Business, MembershipRole } from '../types/api'
import type { sessionApi } from '../services/api'

const BusinessContext = createContext<ReturnType<typeof useBusinessState> | null>(null)
const TenantContext = createContext<{ api: ReturnType<ReturnType<typeof sessionApi>['forBusiness']>; role: MembershipRole } | null>(null)

function useBusinessState() {
  const { api: session } = useAuth()
  if (!session) throw new Error('An active session is required')
  const { listBusinesses, createBusiness } = session
  const cache = useQueryClient()
  const [selected, setSelected] = useState(rememberedBusiness)
  const selectedNow = useRef(selected)
  const [requiresSelection, setRequiresSelection] = useState(false)
  const version = useRef(0)
  const [membershipVersion, setMembershipVersion] = useState(0)
  const businessKey = useMemo(() => ['businesses', membershipVersion], [membershipVersion])
  const memberships = useQuery({
    queryKey: businessKey,
    queryFn: ({ signal }) => listBusinesses(signal),
    refetchOnWindowFocus: 'always',
  })

  function select(id: string) {
    if (!memberships.isSuccess || !memberships.data.some((business) => business.id === id)) return
    selectedNow.current = id
    rememberBusiness(id)
    setSelected(id)
    setRequiresSelection(false)
  }

  async function create(name: string) {
    const business = await createBusiness(name)
    await cache.cancelQueries({ queryKey: businessKey, exact: true })
    if (version.current !== membershipVersion) return
    cache.setQueryData<Business[]>(businessKey, (current = []) => [
      ...current.filter((item) => item.id !== business.id), business,
    ])
    void cache.invalidateQueries({ queryKey: businessKey, exact: true })
  }

  const business = memberships.isSuccess
    ? memberships.data.find((item) => item.id === selected) ??
      (!requiresSelection && selected == null && memberships.data.length === 1 ? memberships.data[0] : undefined)
    : undefined
  const activeId = business?.id

  const deny = useCallback((id: string) => {
    if (activeId !== id || version.current !== membershipVersion ||
        (selectedNow.current !== null && selectedNow.current !== id)) return
    selectedNow.current = null
    rememberBusiness()
    setSelected(null)
    setRequiresSelection(true)
    // A new query key cannot reuse the revoked membership list or its pending reads.
    setMembershipVersion(++version.current)
    const obsolete = { queryKey: businessKey, exact: true }
    void cache.cancelQueries(obsolete).then(() => cache.removeQueries(obsolete))
  }, [activeId, membershipVersion, businessKey, cache])

  return { memberships, business, select, create, deny }
}

export function BusinessProvider({ children }: { children: ReactNode }) {
  return <BusinessContext.Provider value={useBusinessState()}>{children}</BusinessContext.Provider>
}

export function useBusiness() {
  const context = useContext(BusinessContext)
  if (!context) throw new Error('BusinessProvider is required')
  return context
}

export function TenantProvider({ business, api, onDenied, children }: {
  business: Business; api: ReturnType<typeof sessionApi>; onDenied: (id: string) => void; children: ReactNode
}) {
  const mounted = useRef(true)
  const current = useCallback(() => mounted.current, [])
  const denied = useCallback(() => {
    mounted.current = false
    flushSync(() => onDenied(business.id))
  }, [business.id, onDenied])
  useLayoutEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const tenant = useMemo(() => ({ api: api.forBusiness(business.id, current, denied), role: business.role }),
    [api, business.id, business.role, current, denied])
  return <TenantContext.Provider value={tenant}>{children}</TenantContext.Provider>
}

export function useTenant() {
  const context = useContext(TenantContext)
  if (!context) throw new Error('A selected business is required')
  return { ...context, canEdit: context.role !== 'viewer', isOwner: context.role === 'owner' }
}
