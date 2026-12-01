import { useLanguage } from '../hooks/useLanguage'
import { ApiError, apiErrorKey } from '../services/api'

export default function ApiNotice({ error, fallback, statusKey }: {
  error: unknown
  fallback?: string
  statusKey?: string
}) {
  const { t } = useLanguage()
  const key = statusKey ?? apiErrorKey(error, fallback)
  const message = key === 'auth.retryAfter' && error instanceof ApiError
    ? t(key).replace('{seconds}', String(error.retryAfter))
    : t(key)
  return <p className="alert alert-error" role="alert">{message}</p>
}
