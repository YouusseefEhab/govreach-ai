import type {
  AccountConfirmation, AccountRequest, Business, Campaign, CampaignCreate, CampaignUpdate,
  ContentUpdate, GeneratedContent, SavedTextGeneration, Session, TextGenerationRequest,
  CreativeAsset, CreativeComparison, CreativeJob, CreativeJobInput, CreativePlan, CreativePlanInput,
  CreativeReviewDecision, CreativeReviewEvent, CreativeVariant, CreativeVariantDetail, CreativeVariantListing,
} from '../types/api'

const v1 = '/api/v1'
const auth = v1 + '/auth'

type ErrorKind = 'invalid-csrf' | 'business-access-denied'

export class ApiError extends Error {
  readonly status: number
  readonly retryAfter: number | null
  readonly kind?: ErrorKind
  constructor(status: number, retryAfter: number | null = null, kind?: ErrorKind) {
    super(`API request failed (${status})`)
    this.name = 'ApiError'
    this.status = status
    this.retryAfter = retryAfter
    this.kind = kind
  }
}

async function request<T>(
  path: string,
  init: RequestInit,
  onError?: (error: ApiError) => void,
): Promise<T> {
  if (typeof window !== 'undefined' && window.location.protocol !== 'https:') {
    throw new ApiError(403)
  }
  const response = await fetch(path, {
    ...init,
    credentials: 'same-origin',
    redirect: 'error',
    cache: 'no-store',
    referrerPolicy: 'no-referrer',
  })
  if (!response.ok) {
    const value = response.headers.get('Retry-After')
    const seconds = value && /^\d+$/.test(value) ? Number(value) : null
    let kind: ErrorKind | undefined
    if (response.status === 403) {
      const body = await response.json().catch(() => null)
      if (body?.detail === 'Invalid CSRF token.') kind = 'invalid-csrf'
    }
    if (response.status === 404 && response.headers.get('X-MarketPilot-Error') === 'business_access_denied') {
      kind = 'business-access-denied'
    }
    const error = new ApiError(response.status, Number.isSafeInteger(seconds) ? seconds : null, kind)
    onError?.(error)
    if (response.status !== 403) await response.text().catch(() => {})
    throw error
  }
  return response.status === 204 ? undefined as T : await response.json() as T
}

function json(method: string, data: unknown, headers?: HeadersInit): RequestInit {
  const result = new Headers(headers)
  result.set('Content-Type', 'application/json')
  return { method, headers: result, body: JSON.stringify(data) }
}

export const publicApi = {
  health: (signal?: AbortSignal) => request<{ status: string }>('/health', { signal }),
  me: (signal?: AbortSignal, renewIdle = true) =>
    request<Session>(auth + (renewIdle ? '/me' : '/me?renew_idle=false'), { signal }),
  login: (email: string, password: string) =>
    request<Session>(auth + '/login', json('POST', { email, password }, { 'X-MarketPilot-Login': '1' })),
  capabilities: (signal?: AbortSignal) =>
    request<{ registration_enabled: boolean }>(auth + '/capabilities', { signal }),
  requestLink: (action: AccountRequest, email: string) =>
    request<void>(`${auth}/${action}`, json('POST', { email }, { 'X-MarketPilot-Account': '1' })),
  confirmLink: (action: AccountConfirmation, email: string, token: string, password: string) =>
    request<void>(`${auth}/${action}`, json('POST', { email, token, password }, { 'X-MarketPilot-Account': '1' })),
}

export function logoutSession(csrf: string) {
  return request<void>(auth + '/logout', { method: 'POST', headers: { 'X-CSRF-Token': csrf } })
}

interface SessionAccess {
  csrf: string
  current: () => boolean
  expired: () => void
  csrfRejected: () => void
}

export function sessionApi(access: SessionAccess) {
  async function send<T>(
    path: string, init: RequestInit = {}, business?: { id: string; current: () => boolean; denied?: () => void },
  ): Promise<T> {
    const current = () => access.current() && (!business || business.current())
    if (!current()) throw new ApiError(401)
    const headers = new Headers(init.headers)
    if (business) headers.set('X-Business-ID', business.id)
    if (init.method && init.method !== 'GET') headers.set('X-CSRF-Token', access.csrf)
    const data = await request<T>(v1 + path, { ...init, headers }, (error) => {
      if (!current()) return
      if (error.status === 401) access.expired()
      if (error.kind === 'invalid-csrf') access.csrfRejected()
      if (error.kind === 'business-access-denied') business?.denied?.()
    })
    if (!current()) throw new ApiError(401)
    return data
  }

  return {
    listBusinesses: (signal?: AbortSignal) => send<Business[]>('/businesses', { signal }),
    createBusiness: (display_name: string) => send<Business>('/businesses', json('POST', { display_name })),
    forBusiness(businessId: string, current = () => true, denied?: () => void) {
      if (!businessId) throw new Error('A verified business is required')
      const scoped = <T,>(path: string, init?: RequestInit) => send<T>(path, init, { id: businessId, current, denied })
      return {
        listCampaigns: (skip = 0, limit = 20, signal?: AbortSignal) =>
          scoped<Campaign[]>(`/campaigns?skip=${skip}&limit=${limit}`, { signal }),
        getCampaign: (id: number, signal?: AbortSignal) => scoped<Campaign>(`/campaigns/${id}`, { signal }),
        createCampaign: (data: CampaignCreate) => scoped<Campaign>('/campaigns', json('POST', data)),
        updateCampaign: (id: number, data: CampaignUpdate) =>
          scoped<Campaign>(`/campaigns/${id}`, json('PATCH', data)),
        deleteCampaign: (id: number) => scoped<void>(`/campaigns/${id}`, { method: 'DELETE' }),
        generateText: (id: number, data: TextGenerationRequest) =>
          scoped<SavedTextGeneration>(`/campaigns/${id}/generate-text`, json('POST', data)),
        listContents: (id: number, skip = 0, limit = 100, signal?: AbortSignal) =>
          scoped<GeneratedContent[]>(`/campaigns/${id}/contents?skip=${skip}&limit=${limit}`, { signal }),
        updateContent: (id: number, data: ContentUpdate) =>
          scoped<GeneratedContent>(`/contents/${id}`, json('PATCH', data)),
        creative(id: number) {
          const base = `/campaigns/${id}/creative`
          return {
            plans: (signal?: AbortSignal) => scoped<CreativePlan[]>(`${base}-plans`, { signal }),
            jobs: (signal?: AbortSignal) => scoped<CreativeJob[]>(`${base}-jobs`, { signal }),
            assets: (signal?: AbortSignal) => scoped<CreativeAsset[]>(`${base}-assets`, { signal }),
            variants: (signal?: AbortSignal) => scoped<CreativeVariantListing[]>(`${base}-variants`, { signal }),
            variant: (id: string, signal?: AbortSignal) =>
              scoped<CreativeVariantDetail>(`${base}-variants/${encodeURIComponent(id)}`, { signal }),
            reviewHistory: (id: string, before?: number, signal?: AbortSignal) =>
              scoped<CreativeReviewEvent[]>(`${base}-variants/${encodeURIComponent(id)}/history${before === undefined ? '' : `?before_version=${before}`}`, { signal }),
            compare: (left: string, right: string, signal?: AbortSignal) =>
              scoped<CreativeComparison>(`${base}-compare?${new URLSearchParams({ left, right })}`, { signal }),
            plan: (data: CreativePlanInput, signal: AbortSignal) =>
              scoped<CreativePlan>(`${base}-plans`, { ...json('POST', data), signal }),
            queue: (data: CreativeJobInput, key: string, signal: AbortSignal) =>
              scoped<CreativeJob>(`${base}-jobs`, { ...json('POST', data, { 'Idempotency-Key': key }), signal }),
            cancel: (job: string, signal: AbortSignal) =>
              scoped<CreativeJob>(`${base}-jobs/${job}/cancel`, { method: 'POST', signal }),
            retry: (job: string, key: string, signal: AbortSignal) =>
              scoped<CreativeJob>(`${base}-jobs/${job}/retry`, { method: 'POST', signal, headers: { 'Idempotency-Key': key } }),
            upload: (file: File, signal: AbortSignal) =>
              scoped<CreativeAsset>(`${base}-uploads`, { method: 'POST', headers: { 'Content-Type': file.type }, body: file, signal }),
            deleteAsset: (asset: string, signal: AbortSignal) =>
              scoped<void>(`${base}-assets/${encodeURIComponent(asset)}`, { method: 'DELETE', signal }),
            review: (variant: CreativeVariant, decision: CreativeReviewDecision, signal: AbortSignal, reason?: string) =>
              scoped<Pick<CreativeVariant, 'id' | 'review_status' | 'review_version'>>(`${base}-variants/${variant.id}/review`, {
                ...json('PATCH', { decision, expected_version: variant.review_version, ...(reason !== undefined && { reason }) }), signal,
              }),
            preview: (asset: string) => `${v1}/businesses/${encodeURIComponent(businessId)}/creative-assets/${encodeURIComponent(asset)}/media`,
          }
        },
      }
    },
  }
}

export function apiErrorKey(error: unknown, fallback = 'common.error'): string {
  if (error instanceof TypeError) return 'auth.network'
  if (error instanceof ApiError) {
    if (error.status === 401) return 'auth.expired'
    if (error.status === 403) return 'auth.forbidden'
    if (error.status === 429) return error.retryAfter === null ? 'auth.limited' : 'auth.retryAfter'
    if (error.status === 503) return 'auth.unavailable'
  }
  return fallback
}
