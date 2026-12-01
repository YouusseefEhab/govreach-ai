import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, Navigate, useLocation } from 'react-router-dom'
import ApiNotice from '../components/ApiNotice'
import { useAuth } from '../hooks/useAuth'
import { useLanguage } from '../hooks/useLanguage'
import { ApiError, publicApi } from '../services/api'
import type { AccountRequest } from '../types/api'
import { captureAccountLink, safeReturnPath, takeAccountLink } from '../utils/accountLink'

function Panel({ title, children }: { title: string; children: ReactNode }) {
  const { t } = useLanguage()
  return <section className="card account-panel">
    <div className="card__header"><h1>{t(title)}</h1></div>
    <div className="card__body stack">{children}</div>
  </section>
}

export function SessionStatus() {
  const { state, refresh } = useAuth()
  const { t } = useLanguage()
  return state.status === 'error' ? (
    <div className="state">
      <ApiNotice error={state.error} statusKey={
        location.protocol !== 'https:' ? 'auth.httpsRequired' : undefined
      } />
      <button type="button" className="btn btn-ghost" onClick={() => void refresh(true)}>{t('auth.tryAgain')}</button>
    </div>
  ) : <p className="state" role="status">{t('auth.checking')}</p>
}

function useRegistration() {
  return useQuery({
    queryKey: ['auth-capabilities'],
    queryFn: ({ signal }) => publicApi.capabilities(signal),
    retry: false,
  })
}

function useAccountForm() {
  const active = useRef(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [done, setDone] = useState(false)
  const reset = useCallback(() => {
    if (active.current) return false
    setError(null)
    setDone(false)
    return true
  }, [])
  async function submit(work: () => Promise<void>) {
    if (active.current) return
    active.current = true
    setPending(true)
    setError(null)
    try {
      await work()
      setDone(true)
    } catch (cause) {
      setError(cause)
    } finally {
      active.current = false
      setPending(false)
    }
  }
  return { pending, error, done, submit, reset }
}

export function LoginPage() {
  const auth = useAuth()
  const { t } = useLanguage()
  const { state: redirect } = useLocation()
  const registration = useRegistration()
  const form = useAccountForm()
  if (auth.state.status === 'signedIn') return <Navigate to={safeReturnPath(redirect?.from)} replace />
  if (auth.state.status !== 'anonymous') return <SessionStatus />

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    void form.submit(() => auth.login(String(fields.get('email')).trim(), String(fields.get('password'))))
  }

  return <Panel title="auth.login">
    {auth.state.expired && <p className="alert alert-info" role="status">{t('auth.expired')}</p>}
    <form className="stack" onSubmit={submit} aria-busy={form.pending}>
      <fieldset disabled={form.pending} className="account-fields stack">
        <EmailField autoComplete="username" />
        <div className="field">
          <label htmlFor="login-password">{t('auth.password')}</label>
          <input className="input" id="login-password" name="password" type="password"
            autoComplete="current-password" maxLength={1024} required />
        </div>
        {form.error != null && <ApiNotice error={form.error} statusKey={
          form.error instanceof ApiError && form.error.status === 401 ? 'auth.badLogin' : undefined
        } />}
        <button className="btn btn-primary" type="submit">{t(form.pending ? 'auth.signingIn' : 'auth.login')}</button>
      </fieldset>
    </form>
    <div className="row">
      <Link to="/forgot-password">{t('auth.forgot')}</Link>
      <Link to="/request-verification">{t('auth.resend')}</Link>
      {registration.isSuccess && !registration.isFetching && registration.data.registration_enabled === true &&
        <Link to="/register">{t('auth.register')}</Link>}
    </div>
  </Panel>
}

function EmailField({ autoComplete = 'email' }: { autoComplete?: string }) {
  const { t } = useLanguage()
  return <div className="field">
    <label htmlFor="account-email">{t('auth.email')}</label>
    <input className="input" id="account-email" name="email" type="email" dir="ltr"
      autoComplete={autoComplete} required maxLength={254} />
  </div>
}

const accountRequestTitles: Record<AccountRequest, string> = {
  register: 'auth.register',
  'verification/request': 'auth.resend',
  'password-reset/request': 'auth.forgot',
}

export function RegistrationPage() {
  const registration = useRegistration()
  const { t } = useLanguage()
  if (registration.isPending || registration.isFetching) return <p className="state" role="status">{t('common.loading')}</p>
  if (registration.data?.registration_enabled !== true || registration.isError) {
    return <Panel title="auth.registrationClosed"><Link to="/login">{t('auth.login')}</Link></Panel>
  }
  return <RequestLinkPage action="register" />
}

export function RequestLinkPage({ action }: { action: AccountRequest }) {
  const { t } = useLanguage()
  const form = useAccountForm()
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const email = String(new FormData(event.currentTarget).get('email')).trim()
    void form.submit(() => publicApi.requestLink(action, email))
  }
  return <Panel title={accountRequestTitles[action]}>
    {form.done ? <p className="alert alert-info" role="status">{t('auth.linkSent')}</p> : (
      <form className="stack" onSubmit={submit} aria-busy={form.pending}>
        <fieldset disabled={form.pending} className="account-fields stack">
          <EmailField />
          {form.error != null && <ApiNotice error={form.error} fallback="auth.invalid"
            statusKey={action === 'register' && form.error instanceof ApiError && form.error.status === 403
              ? 'auth.registrationClosed' : undefined} />}
          <button type="submit" className="btn btn-primary">{t(form.pending ? 'auth.sending' : 'auth.sendLink')}</button>
        </fieldset>
      </form>
    )}
    <Link to="/login">{t('auth.login')}</Link>
  </Panel>
}

export function ConfirmLinkPage({ reset }: { reset: boolean }) {
  const { t } = useLanguage()
  const { refresh } = useAuth()
  const form = useAccountForm()
  const resetForm = form.reset
  const link = useRef<ReturnType<typeof takeAccountLink>>(null)
  const [hasLink, setHasLink] = useState(false)
  useEffect(() => {
    let mounted = true
    queueMicrotask(() => {
      if (!mounted) return
      link.current = takeAccountLink()
      setHasLink(link.current !== null)
    })
    const onHashChange = () => {
      captureAccountLink()
      const next = takeAccountLink()
      if (resetForm()) {
        link.current = next
        setHasLink(next !== null)
      }
    }
    const onPageHide = () => {
      link.current = null
      setHasLink(false)
    }
    window.addEventListener('hashchange', onHashChange)
    window.addEventListener('pagehide', onPageHide)
    return () => {
      mounted = false
      link.current = null
      window.removeEventListener('hashchange', onHashChange)
      window.removeEventListener('pagehide', onPageHide)
    }
  }, [resetForm])

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const actionLink = link.current
    if (!actionLink) return
    const password = String(new FormData(event.currentTarget).get('password'))
    void form.submit(async () => {
      try {
        await publicApi.confirmLink(reset ? 'password-reset/confirm' : 'verification/confirm',
          actionLink.email, actionLink.token, password)
      } catch (error) {
        if (error instanceof ApiError && error.status === 400) {
          link.current = null
          setHasLink(false)
        }
        throw error
      }
      link.current = null
      setHasLink(false)
      await refresh(true)
    })
  }
  return <Panel title={reset ? 'auth.reset' : 'auth.verify'}>
    {form.done ? <p className="alert alert-info" role="status">{t(reset ? 'auth.resetDone' : 'auth.verifyDone')}</p> :
      hasLink ? <form className="stack" onSubmit={submit} aria-busy={form.pending}>
        <fieldset disabled={form.pending} className="account-fields stack">
          <div className="field">
            <label htmlFor="new-password">{t('auth.newPassword')}</label>
            <input className="input" id="new-password" name="password" type="password" required
              autoComplete="new-password" minLength={15} maxLength={128} aria-describedby="password-hint" />
            <span className="hint" id="password-hint">{t('auth.passwordHint')}</span>
          </div>
          {form.error != null && <ApiNotice error={form.error} fallback="auth.invalid"
            statusKey={form.error instanceof ApiError && form.error.status === 400 ? 'auth.invalidLink' : undefined} />}
          <button type="submit" className="btn btn-primary">{t(form.pending ? 'auth.sending' : 'auth.confirm')}</button>
        </fieldset>
      </form> : <p className="alert alert-error" role="alert">{t('auth.invalidLink')}</p>}
    {!form.done && <Link to={reset ? '/forgot-password' : '/request-verification'}>{t('auth.requestNew')}</Link>}
    <Link to="/login">{t('auth.login')}</Link>
  </Panel>
}
