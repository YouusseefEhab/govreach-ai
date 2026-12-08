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
  const [headline, setHeadline] = useState('')
  const [description, setDescription] = useState('')
  const [selectedPlan, selectPlan] = useState('')
  const [locale, setLocale] = useState<CreativeLocale>(campaign.language === 'arabic' ? 'ar-EG' : 'en')
  const [ratio, setRatio] = useState<CreativeRatio>('1:1')
  const [asset, selectAsset] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<{ cause: unknown; fallback?: string } | null>(null)
  const controller = useRef<AbortController | null>(null)
  const retryKey = useRef<{ fingerprint: string; key: string } | null>(null)
  useEffect(() => {
    const timer = window.setInterval(() => { if (!document.hidden) void refreshMemberships() }, 8000)
    return () => { window.clearInterval(timer); controller.current?.abort() }
  }, [refreshMemberships])

  async function action(execute: (signal: AbortSignal) => Promise<unknown>, validationMessage?: string) {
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
      if (!current.signal.aborted) setError({
        cause: failure,
        fallback: failure instanceof ApiError && failure.status === 422 ? validationMessage : undefined,
      })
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
  const planDetails = plans.data?.find((item) => item.id === plan)
  const arabicEnabled = campaign.language !== 'english'
  const arabicMissing = locale === 'ar-EG' && !planDetails?.arabic_copy_source
  const mediaById = new Map(assets.data?.map((item) => [item.id, item]))
  const inputs = assets.data?.filter((item) => item.kind === 'upload') ?? []
  return (
    <section className="card creative" aria-label={t('creative.title')}>
      <div className="card__header"><h2>{t('creative.title')}</h2></div>
      <div className="card__body stack">
        <p className="muted">{t('creative.synthetic')}</p>
        {canEdit && <>
          <form className="stack" onSubmit={(event) => {
            event.preventDefault()
            const arabicCopy = { headline: headline.trim(), description: description.trim() }
            void action(async (signal) => {
              const saved = await endpoints.plan({
                theme,
                ...(arabicEnabled && (arabicCopy.headline || arabicCopy.description) && { arabic_copy: arabicCopy }),
              }, signal)
              if (!signal.aborted) selectPlan(saved.id)
            }, 'creative.invalidCopy')
          }}>
            {arabicEnabled && <fieldset className="creative__copy stack">
              <legend>{t('creative.arabicCopy')}</legend>
              <p id="creative-copy-help" className="muted">{t('creative.copyHelp')}</p>
              <div className="field">
                <label htmlFor="creative-arabic-headline">{t('creative.arabicHeadline')}</label>
                <input id="creative-arabic-headline" className="input" dir="rtl" lang="ar-EG" aria-describedby="creative-copy-help"
                  maxLength={120} value={headline} required={!!description.trim()} onChange={(event) => setHeadline(event.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="creative-arabic-description">{t('creative.arabicDescription')}</label>
                <textarea id="creative-arabic-description" className="textarea" dir="rtl" lang="ar-EG"
                  aria-describedby="creative-copy-help" maxLength={600} value={description}
                  required={!!headline.trim()} onChange={(event) => setDescription(event.target.value)} />
              </div>
            </fieldset>}
            <div className="row">
              <label>{t('creative.theme')} <select className="select" value={theme} onChange={(event) => setTheme(event.target.value as CreativePlan['theme'])}>
                <option value="blue">{t('creative.blue')}</option><option value="amber">{t('creative.amber')}</option>
              </select></label>
              <button className="btn btn-ghost" type="submit" disabled={pending}>{t('creative.newPlan')}</button>
            </div>
          </form>
          <div className="row">
            <label>{t('creative.upload')} <input type="file" accept="image/png,image/jpeg" disabled={pending} onChange={(event) => {
              const file = event.target.files?.[0]
              event.target.value = ''
              if (!file) return
              if (file.size > 10 * 1024 * 1024) { setError({ cause: new ApiError(413) }); return }
              void action(async (signal) => {
                const uploaded = await endpoints.upload(file, signal)
                if (!signal.aborted) selectAsset(uploaded.id)
              })
            }} /></label>
          </div>
          <form className="row" onSubmit={(event) => {
            event.preventDefault()
            if (!planDetails || arabicMissing) return
            const data: CreativeJobInput = { plan_id: planDetails.id, locale, ratio, ...(asset && { input_asset_id: asset }) }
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
            <button type="submit" className="btn btn-gold" disabled={!planDetails || arabicMissing || pending}
              aria-describedby={arabicMissing && planDetails ? 'creative-arabic-missing' : undefined}>{t('creative.queue')}</button>
          </form>
          {arabicMissing && planDetails && <p id="creative-arabic-missing" role="status">{t('creative.arabicMissing')}</p>}
          {locale === 'ar-EG' && planDetails?.arabic_copy_source && (
            <p className="muted" role="status">{t(`creative.copySource.${planDetails.arabic_copy_source}`)}</p>
          )}
        </>}
        {pending && <p role="status">{t('common.loading')}</p>}
        {error && <ApiNotice error={error.cause} fallback={error.fallback ??
          (error.cause instanceof ApiError && error.cause.status === 409 ? 'creative.conflict' : 'creative.failed')} />}
        <h3>{t('creative.jobs')}</h3>
        <ul className="stack" aria-live="polite">
          {jobs.data?.map((job) => <li key={job.id} className="row">
            <span>{t(`creative.${job.state}`)} · <bdi>{job.locale} / {job.ratio}</bdi></span>
            {canEdit && ['queued', 'running'].includes(job.state) && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => void action((signal) => endpoints.cancel(job.id, signal))}>{t('creative.cancel')}</button>
            )}
            {job.error_code === 'arabic_copy_required' && <span>{t('creative.arabicMissing')}</span>}
            {canEdit && job.error_code !== 'arabic_copy_required' && ['failed', 'canceled'].includes(job.state) && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => queueOrRetry(job.id, (key, signal) => endpoints.retry(job.id, key, signal))}>{t('creative.retry')}</button>
            )}
          </li>)}
        </ul>
        <div className="creative__previews">
          {variants.data?.map((item) => {
            const media = mediaById.get(item.asset_id)
            const job = jobs.data?.find((entry) => entry.id === item.job_id)
            return <article className="card creative__variant" key={item.id} data-ratio={item.ratio}>
              {media && (
                <img src={endpoints.preview(item.asset_id)} alt={t('creative.preview')} loading="lazy"
                  width={media.width} height={media.height} />
              )}
              <p>{t(`creative.${item.review_status}`)} · <bdi>{item.locale} / {item.ratio}</bdi></p>
              <div className="row">
                {isOwner && media && (['approved', 'rejected'] as const).map((decision) => (
                  <button key={decision} type="button" className="btn btn-ghost btn-sm" disabled={pending || item.review_status === decision}
                    onClick={() => void action((signal) => endpoints.review(item, decision, signal))}
                  >{t(decision === 'approved' ? 'det.approve' : 'det.reject')}</button>
                ))}
                {canEdit && job && (
                  <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => {
                    selectPlan(job.plan_id)
                    setLocale(job.locale)
                    setRatio(job.ratio)
                    selectAsset('')
                  }}>{t('creative.useSettings')}</button>
                )}
              </div>
            </article>
          })}
        </div>
      </div>
    </section>
  )
}
