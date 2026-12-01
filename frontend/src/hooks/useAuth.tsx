import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode,
} from 'react'
import { flushSync } from 'react-dom'
import { ApiError, logoutSession, publicApi, sessionApi } from '../services/api'
import type { Session } from '../types/api'
import { createSessionReads, readClock, scheduleDeadline, sessionDeadline, timeRemaining } from '../utils/sessionTiming'

type State =
  | { status: 'loading'; hadSession?: boolean }
  | { status: 'anonymous'; expired: boolean }
  | { status: 'error'; error: unknown }
  | { status: 'signedIn'; session: Session; epoch: number; deadline: NonNullable<ReturnType<typeof sessionDeadline>> }

interface Auth {
  state: State
  api: ReturnType<typeof sessionApi> | null
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  refresh: (block?: boolean) => Promise<void>
}

const AuthContext = createContext<Auth | null>(null)
const businessPreference = 'marketpilot.selectedBusiness'

function hadSession(state: State) {
  return state.status === 'signedIn' || (state.status === 'loading' && state.hadSession === true) ||
    (state.status === 'anonymous' && state.expired)
}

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
  const [reads] = useState(createSessionReads)
  const credentialWrite = useRef(false)
  const deferredRead = useRef(false)
  const channel = useRef<BroadcastChannel | null>(null)

  const publish = useCallback((next: State) => {
    current.current = next
    setState(next)
  }, [])

  const invalidate = useCallback(() => {
    reads.invalidate()
    publish({ status: 'loading', hadSession: hadSession(current.current) })
  }, [reads, publish])

  const signOut = useCallback((expired: boolean) => {
    reads.invalidate()
    rememberBusiness()
    publish({ status: 'anonymous', expired })
  }, [reads, publish])

  const expire = useCallback((snapshot: State) => {
    if (current.current === snapshot) flushSync(() => signOut(true))
  }, [signOut])

  const isCurrent = useCallback((scope: number) => {
    const snapshot = current.current
    if (snapshot.status !== 'signedIn' || snapshot.epoch !== scope) return false
    if (timeRemaining(snapshot.deadline) > 0) return true
    queueMicrotask(() => expire(snapshot))
    return false
  }, [expire])

  const accept = useCallback((session: Session, started: ReturnType<typeof readClock>) => {
    const deadline = sessionDeadline(session, started)
    if (!deadline) {
      reads.invalidate()
      rememberBusiness()
      publish({ status: 'error', error: new ApiError(503) })
      return
    }
    if (timeRemaining(deadline) === 0) {
      signOut(true)
      return
    }
    const active = current.current
    if (active.status === 'signedIn') {
      if (active.session.csrf_token === session.csrf_token && active.session.user.id === session.user.id) {
        publish({ ...active, session, deadline })
        return
      }
      rememberBusiness()
    }
    publish({ status: 'signedIn', session, deadline, epoch: ++epoch.current })
  }, [publish, reads, signOut])

  const refresh = useCallback(async (block = false, renewIdle = true) => {
    const previous = current.current
    if (block) invalidate()
    if (document.hidden) return
    if (credentialWrite.current) {
      deferredRead.current = true
      return
    }
    const read = reads.start()
    if (!read) return
    const started = readClock()
    try {
      const session = await publicApi.me(read.signal, renewIdle)
      if (read.current() && !document.hidden) {
        if (!block && previous.status === 'signedIn' && timeRemaining(previous.deadline) === 0) expire(previous)
        else accept(session, started)
      }
    } catch (error) {
      if (!read.current()) return
      if (error instanceof ApiError && error.status === 401) {
        signOut(hadSession(previous))
      } else {
        publish({ status: 'error', error })
      }
    } finally {
      read.finish()
    }
  }, [accept, expire, invalidate, publish, reads, signOut])

  useEffect(() => {
    if (state.status === 'signedIn') return scheduleDeadline(state.deadline, () => expire(state))
  }, [expire, state])

  useEffect(() => {
    let mounted = true
    let needsCheck = document.hidden
    let restoringPage = false
    queueMicrotask(() => {
      if (mounted && !document.hidden) void refresh(false, false)
    })

    const shield = () => {
      if (current.current.status !== 'anonymous' || credentialWrite.current) {
        needsCheck = true
        flushSync(invalidate)
      }
    }
    const resume = () => {
      if (document.hidden || restoringPage) return
      const snapshot = current.current
      if (snapshot.status === 'signedIn' && timeRemaining(snapshot.deadline) === 0) shield()
      if (needsCheck) {
        needsCheck = false
        void refresh(false, false)
      }
    }
    const onPageShow = (event: PageTransitionEvent) => {
      if (event.persisted && !restoringPage) shield()
      restoringPage = false
      resume()
    }
    const onPageHide = (event: PageTransitionEvent) => {
      restoringPage = event.persisted
      shield()
    }
    const onVisibility = () => {
      if (document.hidden) shield()
      else resume()
    }
    document.addEventListener('visibilitychange', onVisibility)
    document.addEventListener('freeze', shield)
    document.addEventListener('resume', resume)
    window.addEventListener('focus', resume)
    window.addEventListener('pageshow', onPageShow)
    window.addEventListener('pagehide', onPageHide)
    const notifications = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('marketpilot-session')
    channel.current = notifications
    if (notifications) notifications.onmessage = ({ data }) => {
      if (data !== 'changed') return
      rememberBusiness()
      flushSync(invalidate)
      if (document.hidden || restoringPage) needsCheck = true
      else void refresh(false, false)
    }
    return () => {
      mounted = false
      document.removeEventListener('visibilitychange', onVisibility)
      document.removeEventListener('freeze', shield)
      document.removeEventListener('resume', resume)
      window.removeEventListener('focus', resume)
      window.removeEventListener('pageshow', onPageShow)
      window.removeEventListener('pagehide', onPageHide)
      notifications?.close()
      channel.current = null
      reads.cancel()
    }
  }, [refresh, invalidate, reads])

  const api = useMemo(() => state.status === 'signedIn' ? sessionApi({
    csrf: state.session.csrf_token,
    current: () => isCurrent(state.epoch),
    expired: () => {
      flushSync(() => signOut(true))
      channel.current?.postMessage('changed')
    },
    csrfRejected: () => { void refresh(true) },
  }) : null, [state, refresh, signOut, isCurrent])

  function beginCredentialWrite() {
    if (credentialWrite.current) throw new ApiError(409)
    credentialWrite.current = true
    reads.cancel()
    return reads.generation()
  }

  function finishCredentialWrite() {
    credentialWrite.current = false
    if (deferredRead.current) {
      deferredRead.current = false
      void refresh(false, false)
    }
  }

  async function login(email: string, password: string) {
    const started = beginCredentialWrite()
    const clock = readClock()
    try {
      const session = await publicApi.login(email, password)
      rememberBusiness()
      if (reads.generation() === started && !document.hidden) accept(session, clock)
      else deferredRead.current = true
      channel.current?.postMessage('changed')
    } finally {
      finishCredentialWrite()
    }
  }

  async function logout() {
    const snapshot = current.current
    if (snapshot.status !== 'signedIn' || !isCurrent(snapshot.epoch)) throw new ApiError(401)
    const started = beginCredentialWrite()
    try {
      await logoutSession(snapshot.session.csrf_token)
      if (reads.generation() === started) signOut(false)
      else deferredRead.current = true
      channel.current?.postMessage('changed')
    } catch (error) {
      if (reads.generation() === started && error instanceof ApiError) {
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

  // A render can precede its timer callback after the browser resumes.
  const visible: State = state.status === 'signedIn' && (document.hidden || timeRemaining(state.deadline) === 0)
    ? { status: 'loading', hadSession: true } : state
  return <AuthContext.Provider value={{
    state: visible, api: visible.status === 'signedIn' ? api : null, login, logout, refresh,
  }}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const auth = useContext(AuthContext)
  if (!auth) throw new Error('AuthProvider is required')
  return auth
}
