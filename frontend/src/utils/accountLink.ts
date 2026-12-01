import { matchRoutes } from 'react-router-dom'

export const verifyEmailPath = '/verify-email'
export const resetPasswordPath = '/reset-password'
const confirmationRoutes = [{ path: verifyEmailPath }, { path: resetPasswordPath }]
type AccountLink = { email: string; token: string }
let pendingLink: AccountLink | null = null

export function readAccountFragment(location: Pick<Location, 'pathname' | 'hash'>, clear: () => void) {
  if (!location.hash || !matchRoutes(confirmationRoutes, { pathname: location.pathname })) return null
  const hash = location.hash
  clear()
  const fragment = new URLSearchParams(hash.slice(1))
  const [email] = fragment.getAll('email')
  const [token] = fragment.getAll('token')
  if (!email || email.length > 254 || !token || !/^[A-Za-z0-9_-]{43}$/.test(token) ||
      fragment.getAll('email').length !== 1 || fragment.getAll('token').length !== 1) return null
  return { email, token }
}

export function captureAccountLink() {
  pendingLink = readAccountFragment(location, () => {
    const safeUrl = new URL(location.href)
    safeUrl.hash = ''
    safeUrl.search = ''
    history.replaceState(history.state, '', safeUrl)
  })
}

export function takeAccountLink() {
  const link = pendingLink
  pendingLink = null
  return link
}

export function safeReturnPath(value: unknown) {
  return typeof value === 'string' && /^\/(?:businesses|campaigns(?:\/new|\/[1-9]\d*)?)$/.test(value)
    ? value : '/businesses'
}
