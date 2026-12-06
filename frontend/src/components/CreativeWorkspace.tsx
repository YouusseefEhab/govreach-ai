import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useBusiness, useTenant } from '../hooks/useBusiness'
import { useLanguage } from '../hooks/useLanguage'
import { ApiError } from '../services/api'
import type { Campaign, CreativeJobInput, CreativeLocale, CreativePlan, CreativeRatio } from '../types/api'
import ApiNotice from './ApiNotice'

export default function CreativeWorkspace({ campaign }: { campaign: Campaign }) {
  const { api, canEdit, isOwner } = useTenant()
  const { memberships } = useBusiness()
  const { refetch: refreshMemberships } = memberships
  const { t } = useLanguage()
  const qc = useQueryClient()
  const endpoints = api.creative(campaign.id)
  const query = ['creative', campaign.id]
  const plans = useQuery({ queryKey: [...query, 'plans'], queryFn: ({ signal }) => endpoints.plans(signal) })
  const jobs = useQuery({
    queryKey: [...query, 'jobs'], queryFn: ({ signal }) => endpoints.jobs(signal), enabled: plans.isSuccess,
    refetchInterval: (state) => state.state.data?.some((job) => ['queued', 'running'].includes(job.state)) ? 2000 : 8000,
  })
  const refreshMedia = () => jobs.data?.some((job) => ['queued', 'running'].includes(job.state)) ? 2200 : 8000
  const assets = useQuery({
    queryKey: [...query, 'assets'], queryFn: ({ signal }) => endpoints.assets(signal), enabled: plans.isSuccess,
    refetchInterval: refreshMedia,
  })
  const variants = useQuery({
    queryKey: [...query, 'variants'], queryFn: ({ signal }) => endpoints.variants(signal), enabled: plans.isSuccess,
    refetchInterval: refreshMedia,
  })
  const [theme, setTheme] = useState<CreativePlan['theme']>('blue')
  const [selectedPlan, selectPlan] = useState('')
  const [locale, setLocale] = useState<CreativeLocale>(campaign.language === 'arabic' ? 'ar-EG' : 'en')
  const [ratio, setRatio] = useState<CreativeRatio>('1:1')
  const [asset, selectAsset] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const controller = useRef<AbortController | null>(null)
  const retryKey = useRef<{ fingerprint: string; key: string } | null>(null)
  useEffect(() => {
    const timer = window.setInterval(() => { if (!document.hidden) void refreshMemberships() }, 8000)
    return () => { window.clearInterval(timer); controller.current?.abort() }
  }, [refreshMemberships])

  async function action(execute: (signal: AbortSignal) => Promise<unknown>) {
    if (controller.current) return
    const current = new AbortController()
    controller.current = current
    setPending(true)
    setError(null)
    try {
      await execute(current.signal)
      if (!current.signal.aborted) {
        await qc.cancelQueries({ queryKey: query })
        await qc.invalidateQueries({ queryKey: query })
      }
    } catch (failure) {
      if (!current.signal.aborted) setError(failure)
    } finally {
      if (!current.signal.aborted) setPending(false)
      if (controller.current === current) controller.current = null
    }
  }

  function queueOrRetry(fingerprint: string, send: (key: string, signal: AbortSignal) => Promise<unknown>) {
    void action(async (signal) => {
      if (retryKey.current?.fingerprint !== fingerprint) retryKey.current = { fingerprint, key: crypto.randomUUID() }
      await send(retryKey.current.key, signal)
      retryKey.current = null
    })
  }

  if (plans.isPending) return <p role="status">{t('common.loading')}</p>
  const loadError = plans.error ?? jobs.error ?? assets.error ?? variants.error
  if (loadError) return <ApiNotice error={loadError} fallback="creative.unavailable" />
  const plan = selectedPlan || plans.data?.[0]?.id
  const inputs = assets.data?.filter((item) => item.kind === 'upload') ?? []
  return (
    <section className="card creative" aria-label={t('creative.title')}>
      <div className="card__header"><h2>{t('creative.title')}</h2></div>
      <div className="card__body stack">
        <p className="muted">{t('creative.synthetic')}</p>
        {canEdit && <>
          <div className="row">
            <label>{t('creative.theme')} <select className="select" value={theme} onChange={(event) => setTheme(event.target.value as CreativePlan['theme'])}>
              <option value="blue">{t('creative.blue')}</option><option value="amber">{t('creative.amber')}</option>
            </select></label>
            <button className="btn btn-ghost" type="button" disabled={pending} onClick={() => void action(async (signal) => {
              const saved = await endpoints.plan(theme, signal)
              if (!signal.aborted) selectPlan(saved.id)
            })}>{t('creative.newPlan')}</button>
            <label>{t('creative.upload')} <input type="file" accept="image/png,image/jpeg" disabled={pending} onChange={(event) => {
              const file = event.target.files?.[0]
              event.target.value = ''
              if (!file) return
              if (file.size > 10 * 1024 * 1024) { setError(new ApiError(413)); return }
              void action(async (signal) => {
                const uploaded = await endpoints.upload(file, signal)
                if (!signal.aborted) selectAsset(uploaded.id)
              })
            }} /></label>
          </div>
          <form className="row" onSubmit={(event) => {
            event.preventDefault()
            if (!plan) return
            const data: CreativeJobInput = { plan_id: plan, locale, ratio, ...(asset && { input_asset_id: asset }) }
            queueOrRetry(JSON.stringify(data), (key, signal) => endpoints.queue(data, key, signal))
          }}>
            <label>{t('creative.plan')} <select className="select" value={plan ?? ''} onChange={(event) => selectPlan(event.target.value)}>
              {!plan && <option value="">{t('creative.noPlan')}</option>}
              {plans.data?.map((item) => <option key={item.id} value={item.id}>{item.revision}</option>)}
            </select></label>
            <label>{t('camp.col.language')} <select aria-label={t('camp.col.language')} className="select" value={locale} onChange={(event) => setLocale(event.target.value as CreativeLocale)}>
              {campaign.language !== 'arabic' && <option value="en">English</option>}
              {campaign.language !== 'english' && <option value="ar-EG">العربية المصرية</option>}
            </select></label>
            <label>{t('creative.ratio')} <select className="select" value={ratio} onChange={(event) => setRatio(event.target.value as CreativeRatio)}>
              <option>1:1</option><option>9:16</option><option>16:9</option>
            </select></label>
            <label>{t('creative.reference')} <select className="select" value={asset} onChange={(event) => selectAsset(event.target.value)}>
              <option value="">{t('creative.noReference')}</option>
              {inputs.map((item, index) => <option key={item.id} value={item.id}>{index + 1} · {item.width} × {item.height}</option>)}
            </select></label>
            <button type="submit" className="btn btn-gold" disabled={!plan || pending}>{t('creative.queue')}</button>
          </form>
        </>}
        {pending && <p role="status">{t('common.loading')}</p>}
        {error != null && <ApiNotice error={error} fallback={error instanceof ApiError && error.status === 409 ? 'creative.conflict' : 'creative.failed'} />}
        <h3>{t('creative.jobs')}</h3>
        <ul className="stack" aria-live="polite">
          {jobs.data?.map((job) => <li key={job.id} className="row">
            <span>{t(`creative.${job.state}`)} · <bdi>{job.locale} / {job.ratio}</bdi></span>
            {canEdit && ['queued', 'running'].includes(job.state) && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => void action((signal) => endpoints.cancel(job.id, signal))}>{t('creative.cancel')}</button>
            )}
            {canEdit && ['failed', 'canceled'].includes(job.state) && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => queueOrRetry(job.id, (key, signal) => endpoints.retry(job.id, key, signal))}>{t('creative.retry')}</button>
            )}
          </li>)}
        </ul>
        {variants.data?.map((item) => (
          <article className="card creative__variant" key={item.id}>
            {assets.data?.some((asset) => asset.id === item.asset_id) && (
              <img src={endpoints.preview(item.asset_id)} alt={t('creative.preview')} loading="lazy" />
            )}
            <p>{t(`creative.${item.review_status}`)} · <bdi>{item.locale} / {item.ratio}</bdi></p>
            <div className="row">
              {isOwner && assets.data?.some((asset) => asset.id === item.asset_id) && (['approved', 'rejected'] as const).map((decision) => (
                <button key={decision} type="button" className="btn btn-ghost btn-sm" disabled={pending || item.review_status === decision}
                  onClick={() => void action((signal) => endpoints.review(item, decision, signal))}
                >{t(decision === 'approved' ? 'det.approve' : 'det.reject')}</button>
              ))}
              {canEdit && jobs.data?.some((job) => job.id === item.job_id) && (
                <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => {
                  const job = jobs.data?.find((entry) => entry.id === item.job_id)
                  if (!job) return
                  selectPlan(job.plan_id)
                  setLocale(job.locale)
                  setRatio(job.ratio)
                  selectAsset('')
                }}>{t('creative.useSettings')}</button>
              )}
            </div>
          </article>
        ))}
      </div>
    </section>
  )
}
