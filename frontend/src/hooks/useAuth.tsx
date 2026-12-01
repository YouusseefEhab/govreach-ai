import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode,
} from 'react'
import { flushSync } from 'react-dom'
import { ApiError, logoutSession, publicApi, sessionApi } from '../services/api'
import type { Session } from '../types/api'

type State =
  | { status: 'loading' }
  | { status: 'anonymous'; expired: boolean }
  | { status: 'error'; error: unknown }
  | { status: 'signedIn'; session: Session; epoch: number }

interface Auth {
  state: State
  api: ReturnType<typeof sessionApi> | null
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: (block?: boolean) => Promise<void>
}

const AuthContext = createContext<Auth | null>(null)
const businessPreference = 'marketpilot.selectedBusiness'

export function rememberBusiness(id?: string) {
  try {
    if (id) sessionStorage.setItem(businessPreference, id)
    else sessionStorage.removeItem(businessPreference)
  } catch {
    // Browser storage can be disabled. Selection still works for this visit.
  }
}

export function rememberedBusiness() {
  try {
    return sessionStorage.getItem(businessPreference)
  } catch {
    return null
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State>({ status: 'loading' })
  const current = useRef(state)
  const epoch = useRef(0)
  const generation = useRef(0)
  const activeRead = useRef<AbortController | null>(null)
  const credentialWrite = useRef(false)
  const deferredRead = useRef(false)
  const channel = useRef<BroadcastChannel | null>(null)

  const isCurrent = useCallback((snapshot: State) => current.current === snapshot, [])

  const publish = useCallback((next: State) => {
    current.current = next
    setState(next)
  }, [])

  const cancelRead = useCallback(() => {
    const read = activeRead.current
    activeRead.current = null
    read?.abort()
  }, [])

  const invalidate = useCallback(() => {
    generation.current++
    cancelRead()
    publish({ status: 'loading' })
  }, [cancelRead, publish])

  const signOut = useCallback((expired: boolean) => {
    generation.current++
    cancelRead()
    rememberBusiness()
    publish({ status: 'anonymous', expired })
  }, [cancelRead, publish])

  const accept = useCallback((session: Session, previous: State, rotateScope = false) => {
    if (!rotateScope && previous.status === 'signedIn' &&
        previous.session.csrf_token === session.csrf_token && previous.session.user.id === session.user.id) {
      publish(previous)
      return
    }
    if (previous.status === 'signedIn' && previous.session.user.id !== session.user.id) rememberBusiness()
    publish({ status: 'signedIn', session, epoch: ++epoch.current })
  }, [publish])

  const refresh = useCallback(async (block = false) => {
    const previous = current.current
    if (block) invalidate()
    if (credentialWrite.current) {
      deferredRead.current = true
      return
    }
    if (activeRead.current) return
    const read = new AbortController()
    const started = generation.current
    activeRead.current = read
    const isLive = () => activeRead.current === read && generation.current === started
    try {
      const session = await publicApi.me(read.signal)
      if (isLive()) accept(session, previous, block)
    } catch (error) {
      if (!isLive()) return
      if (error instanceof ApiError && error.status === 401) {
        signOut(previous.status === 'signedIn' || (previous.status === 'anonymous' && previous.expired))
      } else {
        publish({ status: 'error', error })
      }
    } finally {
      if (activeRead.current === read) activeRead.current = null
    }
  }, [accept, invalidate, publish, signOut])

  useEffect(() => {
    let mounted = true
    queueMicrotask(() => {
      if (mounted) void refresh()
    })
    const onFocus = () => {
      if (current.current.status === 'signedIn') void refresh()
    }
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted) void refresh(true)
    }
    const onPageHide = (event: PageTransitionEvent) => {
      if (event.persisted && current.current.status === 'signedIn') {
        flushSync(invalidate)
      }
    }
    window.addEventListener('focus', onFocus)
    window.addEventListener('pageshow', onPageShow)
    window.addEventListener('pagehide', onPageHide)
    const notifications = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('marketpilot-session')
    channel.current = notifications
    if (notifications) notifications.onmessage = ({ data }) => {
      if (data !== 'changed') return
      rememberBusiness()
      flushSync(invalidate)
      void refresh()
    }
    return () => {
      mounted = false
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('pageshow', onPageShow)
      window.removeEventListener('pagehide', onPageHide)
      notifications?.close()
      channel.current = null
      cancelRead()
    }
  }, [refresh, invalidate, cancelRead])

  const api = useMemo(() => state.status === 'signedIn' ? sessionApi({
    csrf: state.session.csrf_token,
    current: () => isCurrent(state),
    expired: () => {
      signOut(true)
      channel.current?.postMessage('changed')
    },
    csrfRejected: () => { void refresh(true) },
  }) : null, [state, refresh, signOut, isCurrent])

  function beginCredentialWrite() {
    if (credentialWrite.current) throw new ApiError(409)
    credentialWrite.current = true
    cancelRead()
    return generation.current
  }

  function finishCredentialWrite() {
    credentialWrite.current = false
    if (deferredRead.current) {
      deferredRead.current = false
      void refresh()
    }
  }

  async function login(email: string, password: string) {
    const started = beginCredentialWrite()
    try {
      const session = await publicApi.login(email, password)
      rememberBusiness()
      if (generation.current === started) accept(session, current.current)
      else deferredRead.current = true
      channel.current?.postMessage('changed')
    } finally {
      finishCredentialWrite()
    }
  }

  async function logout() {
    const snapshot = current.current
    if (snapshot.status !== 'signedIn') throw new ApiError(401)
    const started = beginCredentialWrite()
    try {
      await logoutSession(snapshot.session.csrf_token)
      if (generation.current === started) signOut(false)
      else deferredRead.current = true
      channel.current?.postMessage('changed')
    } catch (error) {
      if (generation.current === started && error instanceof ApiError) {
        if (error.status === 401) {
          signOut(true)
          channel.current?.postMessage('changed')
        }
        if (error.kind === 'invalid-csrf') void refresh(true)
      }
      throw error
    } finally {
      finishCredentialWrite()
    }
  }

  return <AuthContext.Provider value={{ state, api, login, logout, refresh }}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const auth = useContext(AuthContext)
  if (!auth) throw new Error('AuthProvider is required')
  return auth
}
