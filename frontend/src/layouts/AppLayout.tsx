import { useRef, useState } from 'react'
import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import { useLanguage } from '../hooks/useLanguage'
import ApiNotice from '../components/ApiNotice'

export default function AppLayout() {
  const { lang, setLang, t } = useLanguage()
  const { state, logout } = useAuth()
  const navigate = useNavigate()
  const loggingOut = useRef(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)
  async function signOut() {
    if (loggingOut.current) return
    loggingOut.current = true
    setPending(true)
    setError(null)
    try {
      await logout()
      navigate('/login', { replace: true })
    } catch (cause) {
      setError(cause)
    } finally {
      loggingOut.current = false
      setPending(false)
    }
  }
  const linkClass = ({ isActive }: { isActive: boolean }) =>
    isActive ? 'active' : ''

  return (
    <div className="app">
      <header className="app-header">
        <div className="app-header__inner">
          <NavLink to="/" className="brand">
            <span className="brand__emblem" aria-hidden="true">
              <img
                src="/marketpilot-mark.png"
                alt=""
                style={{ width: 38, height: 38, objectFit: 'contain' }}
              />
            </span>
            <span className="brand__title">
              <b>{t('brand.name')}</b>
              <span>{t('brand.tagline')}</span>
            </span>
          </NavLink>
          <nav className="app-nav" aria-label={t('auth.navigation')}>
            <NavLink to="/" end className={linkClass}>
              {t('nav.home')}
            </NavLink>
            {state.status === 'signedIn' ? <>
              <NavLink to="/businesses" end className={linkClass}>{t('business.title')}</NavLink>
              <NavLink to="/campaigns" className={linkClass}>{t('nav.campaigns')}</NavLink>
              <button type="button" className="btn btn-ghost btn-sm" disabled={pending}
                onClick={() => void signOut()}>{t(pending ? 'auth.signingOut' : 'auth.logout')}</button>
            </> : <NavLink to="/login" className={linkClass}>{t('auth.login')}</NavLink>}
          </nav>
          <div className="lang-toggle" role="group" aria-label={t('auth.language')}>
            <button
              type="button"
              className={lang === 'en' ? 'active' : ''}
              onClick={() => setLang('en')}
              aria-pressed={lang === 'en'}
            >
              {t('lang.en')}
            </button>
            <button
              type="button"
              className={lang === 'ar' ? 'active' : ''}
              onClick={() => setLang('ar')}
              aria-pressed={lang === 'ar'}
            >
              {t('lang.ar')}
            </button>
          </div>
        </div>
      </header>
      <main className="app-main">
        {state.status === 'signedIn' && error != null && <ApiNotice error={error} />}
        <Outlet />
      </main>
      <footer className="app-footer">
        <p className="disclaimer">{t('home.disclaimer')}</p>
        <p style={{ marginTop: 6 }}>
          <bdi>{t('brand.name')}</bdi> · {t('brand.prototype')}
        </p>
      </footer>
    </div>
  )
}
