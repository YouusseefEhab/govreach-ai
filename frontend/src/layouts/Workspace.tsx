import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Link, Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom'
import ApiNotice from '../components/ApiNotice'
import { useAuth } from '../hooks/useAuth'
import { BusinessProvider, TenantProvider, useBusiness, useTenant } from '../hooks/useBusiness'
import { useLanguage } from '../hooks/useLanguage'
import { SessionStatus } from '../pages/Account'
import { safeReturnPath } from '../utils/accountLink'
import { timeRemaining } from '../utils/sessionTiming'

function PrivateCache({ children }: { children: ReactNode }) {
  const [cache] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false } } }))
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      // React's development StrictMode immediately remounts the same cache.
      queueMicrotask(() => {
        if (!mounted.current) {
          void cache.cancelQueries()
          cache.clear()
        }
      })
    }
  }, [cache])
  return <QueryClientProvider client={cache}>{children}</QueryClientProvider>
}

export function RequireSession() {
  const { state } = useAuth()
  const { pathname } = useLocation()
  if (state.status === 'anonymous') return <Navigate to="/login" replace state={{ from: safeReturnPath(pathname) }} />
  if (state.status !== 'signedIn' || document.hidden || timeRemaining(state.deadline) === 0) return <SessionStatus />
  return <PrivateCache key={state.epoch}><BusinessProvider><Outlet /></BusinessProvider></PrivateCache>
}

function BusinessStatus() {
  const { memberships } = useBusiness()
  const { t } = useLanguage()
  return memberships.isError ? <div className="state">
    <ApiNotice error={memberships.error} />
    <button type="button" className="btn btn-ghost" onClick={() => void memberships.refetch()}>{t('auth.tryAgain')}</button>
  </div> : <p className="state" role="status">{t('common.loading')}</p>
}

export function RequireBusiness() {
  const { memberships, business, deny } = useBusiness()
  const { state, api } = useAuth()
  if (!memberships.isSuccess) return <BusinessStatus />
  if (!business || state.status !== 'signedIn' || !api) return <Navigate to="/businesses" replace />
  return <PrivateCache key={`${state.epoch}:${business.id}:${business.role}`}>
    <TenantProvider business={business} api={api} onDenied={deny}>
      <div className="stack">
        <BusinessSelector />
        <Outlet />
      </div>
    </TenantProvider>
  </PrivateCache>
}

function BusinessSelector({ goToCampaigns = false }: { goToCampaigns?: boolean }) {
  const { memberships, business, select } = useBusiness()
  const { t } = useLanguage()
  const id = useId()
  const navigate = useNavigate()
  if (!memberships.data?.length) return null
  return <div className="row business-picker">
    <label htmlFor={id}>{t('business.select')}</label>
    <select id={id} className="select" value={business?.id ?? ''} onChange={(event) => {
      select(event.target.value)
      navigate('/campaigns', { replace: !goToCampaigns })
    }}>
      <option value="" disabled>{t('business.choose')}</option>
      {memberships.data.map((item) => <option key={item.id} value={item.id}>
        {item.display_name} · {t(`business.role.${item.role}`)}
      </option>)}
    </select>
    {business && <span className="badge badge-neutral">{t(`business.role.${business.role}`)}</span>}
    {business && goToCampaigns && <Link to="/campaigns">{t('nav.campaigns')}</Link>}
  </div>
}

export function BusinessesPage() {
  const { memberships, create } = useBusiness()
  const { t } = useLanguage()
  const active = useRef(false)
  const [pending, setPending] = useState(false)
  const [name, setName] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [saved, setSaved] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (active.current || !name.trim()) return
    active.current = true
    setPending(true)
    setError(null)
    setSaved(false)
    try {
      await create(name.trim())
      setName('')
      setSaved(true)
    } catch (cause) {
      setError(cause)
    } finally {
      active.current = false
      setPending(false)
    }
  }
  if (!memberships.isSuccess) return <BusinessStatus />
  return <section className="card account-panel">
    <div className="card__header"><h1>{t('business.title')}</h1></div>
    <div className="card__body stack">
      {memberships.data.length ? <BusinessSelector goToCampaigns /> :
        <p>{t('business.empty')}</p>}
      {saved && <p className="alert alert-info" role="status">{t('business.saved')}</p>}
      <form className="stack" onSubmit={(event) => void submit(event)} aria-busy={pending}>
        <div className="field">
          <label htmlFor="business-name">{t('business.name')}</label>
          <input id="business-name" className="input" dir="auto" required maxLength={120}
            value={name} onChange={(event) => setName(event.target.value)} disabled={pending} />
        </div>
        {error != null && <ApiNotice error={error} fallback="auth.invalid" />}
        <button type="submit" className="btn btn-primary" disabled={pending || !name.trim()}>
          {t(pending ? 'det.saving' : 'business.create')}
        </button>
      </form>
    </div>
  </section>
}

export function RequireEditor() {
  const { canEdit } = useTenant()
  const { t } = useLanguage()
  return canEdit ? <Outlet /> : <div className="state">
    <ApiNotice error={null} statusKey="auth.forbidden" />
    <Link to="/campaigns">{t('det.back')}</Link>
  </div>
}
