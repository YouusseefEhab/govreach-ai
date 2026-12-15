import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useBusiness, useTenant } from '../hooks/useBusiness'
import { useLanguage } from '../hooks/useLanguage'
import { ApiError } from '../services/api'
import type { Campaign, CreativeJobInput, CreativeLocale, CreativePlan, CreativeRatio, CreativeReviewEvent, CreativeVariant } from '../types/api'
import ApiNotice from './ApiNotice'
import { CreativeComparison, CreativeInspector, CreativePreview } from './CreativeReview'
import { formatPlanRevision, resolveCreativeVariants, supportsCreativeReview } from '../utils/creativeVariants'

export default function CreativeWorkspace({ campaign }: { campaign: Campaign }) {
  const { api, canEdit, isOwner } = useTenant()
  const { memberships } = useBusiness()
  const { refetch: refreshMemberships } = memberships
  const { t, lang } = useLanguage()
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
  // The worker seals the private media and completes the job in the same transaction.
  const completed = jobs.data?.find((job) => job.simulated_image && job.state === 'completed')?.id
  useEffect(() => {
    if (completed) void qc.invalidateQueries({ queryKey: ['creative', campaign.id, 'variants'] })
  }, [campaign.id, completed, qc])
  const [theme, setTheme] = useState<CreativePlan['theme']>('blue')
  const [headline, setHeadline] = useState('')
  const [description, setDescription] = useState('')
  const [englishHeadline, setEnglishHeadline] = useState('')
  const [englishDescription, setEnglishDescription] = useState('')
  const [selectedPlan, selectPlan] = useState('')
  const [locale, setLocale] = useState<CreativeLocale>(campaign.language === 'arabic' ? 'ar-EG' : 'en')
  const [ratio, setRatio] = useState<CreativeRatio>('1:1')
  const [asset, selectAsset] = useState('')
  const [video, setVideo] = useState(false)
  const [duration, setDuration] = useState('6')
  const [inspected, inspect] = useState('')
  const [revision, setRevision] = useState<CreativeReviewEvent | null>(null)
  const planSelector = useRef<HTMLSelectElement>(null)
  const inspectionTrigger = useRef<HTMLButtonElement | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<{ cause: unknown; fallback?: string } | null>(null)
  const controller = useRef<AbortController | null>(null)
  const retryKey = useRef<{ fingerprint: string; key: string } | null>(null)
  useEffect(() => {
    const timer = window.setInterval(() => { if (!document.hidden) void refreshMemberships() }, 8000)
    return () => { window.clearInterval(timer); controller.current?.abort() }
  }, [refreshMemberships])

  async function action(execute: (signal: AbortSignal) => Promise<unknown>, validationMessage?: string) {
    if (controller.current) return false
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
      return !current.signal.aborted
    } catch (failure) {
      if (!current.signal.aborted) {
        setError({
          cause: failure,
          fallback: failure instanceof ApiError && failure.status === 422 ? validationMessage : undefined,
        })
        if (failure instanceof ApiError && failure.status === 409) await qc.invalidateQueries({ queryKey: query })
      }
      return false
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

  function reuseSettings(version: CreativeVariant) {
    selectPlan(version.plan_id)
    setLocale(version.locale)
    setRatio(version.ratio)
    setVideo(version.duration_seconds != null)
    setDuration(String(version.duration_seconds ?? 6))
    selectAsset('')
  }

  if (plans.isPending) return <p role="status">{t('common.loading')}</p>
  const loadError = plans.error ?? jobs.error ?? assets.error ?? variants.error
  if (loadError) return <ApiNotice error={loadError} fallback="creative.unavailable" />
  const plan = selectedPlan || plans.data?.[0]?.id
  const planDetails = plans.data?.find((item) => item.id === plan)
  const arabicEnabled = campaign.language !== 'english'
  const arabicMissing = locale === 'ar-EG' && !planDetails?.arabic_copy_source
  const videoEnabled = !!planDetails?.video_enabled
  const renderVideo = videoEnabled && video
  const englishVideoMissing = renderVideo && locale === 'en' && !planDetails?.english_video_copy_available
  const mediaById = new Map(assets.data?.map((item) => [item.id, item]))
  const listed = variants.data ?? []
  const versions = resolveCreativeVariants(listed, mediaById, jobs.data ?? [], plans.data ?? [])
  const advancedReview = listed.every(supportsCreativeReview)
  const revisionNumber = new Intl.NumberFormat(lang === 'ar' ? 'ar-EG' : 'en')
  const inputs = assets.data?.filter((item) => renderVideo ? item.video_reference : item.kind === 'upload') ?? []
  const reference = inputs.some((item) => item.id === asset) ? asset : ''
  const simulate = planDetails?.simulated_image_enabled && !renderVideo && !reference
  const simulationPending = jobs.isPending || jobs.data?.some((job) =>
    job.simulated_image && (job.state === 'queued' || job.state === 'running'))
  const generating = !!(simulate && simulationPending)
  const ownerCopyEnabled = isOwner && videoEnabled && campaign.language !== 'arabic'
  const videoDuration = Number(duration)
  return (
    <section className="card creative" aria-label={t('creative.title')}>
      <div className="card__header"><h2>{t('creative.title')}</h2></div>
      <div className="card__body stack">
        <p className="muted">{t('creative.synthetic')}</p>
        {canEdit && <>
          <form className="stack" onSubmit={(event) => {
            event.preventDefault()
            const arabicCopy = { headline: headline.trim(), description: description.trim() }
            const englishCopy = { headline: englishHeadline.trim(), description: englishDescription.trim() }
            void action(async (signal) => {
              const saved = await endpoints.plan({
                theme,
                ...(arabicEnabled && (arabicCopy.headline || arabicCopy.description) && { arabic_copy: arabicCopy }),
                ...(ownerCopyEnabled && (englishCopy.headline || englishCopy.description) && { english_video_copy: englishCopy }),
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
            {ownerCopyEnabled && <fieldset className="creative__copy stack">
              <legend>{t('creative.englishReviewCopy')}</legend>
              <p className="muted">{t('creative.englishReviewHelp')}</p>
              <div className="field">
                <label htmlFor="creative-english-headline">{t('creative.englishHeadline')}</label>
                <input id="creative-english-headline" className="input" dir="ltr" lang="en" maxLength={120}
                  value={englishHeadline} required={!!englishDescription.trim()} onChange={(event) => setEnglishHeadline(event.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="creative-english-description">{t('creative.englishDescription')}</label>
                <textarea id="creative-english-description" className="textarea" dir="ltr" lang="en" maxLength={600}
                  value={englishDescription} required={!!englishHeadline.trim()} onChange={(event) => setEnglishDescription(event.target.value)} />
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
          {revision && <div className="creative__review-item stack">
            <p role="status">{t('creative.revisionQueuedHelp')}</p>
            <p className="creative__review-reason" dir="auto">{revision.reason}</p>
            <button type="button" className="btn btn-ghost btn-sm" disabled={pending}
              onClick={() => setRevision(null)}>{t('creative.clearRevision')}</button>
          </div>}
          {!planDetails && <p className="muted">{t('creative.planFirst')}</p>}
          <form className="row" onSubmit={(event) => {
            event.preventDefault()
            if (!planDetails || arabicMissing || englishVideoMissing || generating) return
            if (renderVideo && (!Number.isInteger(videoDuration) || videoDuration < 6 || videoDuration > 15)) return
            const data: CreativeJobInput = {
              plan_id: planDetails.id, locale, ratio, ...(reference && { input_asset_id: reference }),
              ...(renderVideo && { duration_seconds: videoDuration }),
              ...(revision && { revision_request_id: revision.id }),
            }
            queueOrRetry(JSON.stringify(data), async (key, signal) => {
              await endpoints.queue(data, key, signal)
              if (!signal.aborted) setRevision(null)
            })
          }}>
            <label>{t('creative.plan')} <select ref={planSelector} className="select" value={planDetails?.id ?? ''}
              onChange={(event) => selectPlan(event.target.value)}>
              {!planDetails && <option value="">{t('creative.noPlan')}</option>}
              {plans.data?.map((item) => <option key={item.id} value={item.id}>{item.revision}</option>)}
            </select></label>
            {videoEnabled && <label>{t('creative.format')} <select className="select" disabled={!!revision} value={renderVideo ? 'video' : 'image'}
              onChange={(event) => setVideo(event.target.value === 'video')}>
              <option value="image">{t('creative.image')}</option>
              <option value="video">{t('creative.video')}</option>
            </select></label>}
            {renderVideo && <label>{t('creative.duration')} <input className="input" type="number" min={6} max={15}
              step={1} required value={duration} onChange={(event) => setDuration(event.target.value)} /></label>}
            <label>{t('camp.col.language')} <select aria-label={t('camp.col.language')} className="select" value={locale} onChange={(event) => setLocale(event.target.value as CreativeLocale)}>
              {campaign.language !== 'arabic' && <option value="en">English</option>}
              {campaign.language !== 'english' && <option value="ar-EG">العربية المصرية</option>}
            </select></label>
            <label>{t('creative.ratio')} <select className="select" value={ratio} onChange={(event) => setRatio(event.target.value as CreativeRatio)}>
              <option>1:1</option><option>9:16</option><option>16:9</option>
            </select></label>
            <label>{t('creative.reference')} <select className="select" value={reference} onChange={(event) => selectAsset(event.target.value)}>
              <option value="">{t('creative.noReference')}</option>
              {inputs.map((item, index) => <option key={item.id} value={item.id}>{index + 1} · {item.width} × {item.height}</option>)}
            </select></label>
            {simulate && <strong>{t('creative.simulated')}</strong>}
            <button type="submit" className="btn btn-gold" disabled={!planDetails || arabicMissing || englishVideoMissing || pending || generating
              || (!!revision && video && !videoEnabled)}
              aria-describedby={arabicMissing && planDetails ? 'creative-arabic-missing' : englishVideoMissing ? 'creative-english-missing'
                : simulate ? 'creative-simulation-help' : undefined}
            >{t(renderVideo ? 'creative.queueVideo' : simulate ? 'creative.generateAI' : 'creative.queue')}</button>
          </form>
          {simulate && <p id="creative-simulation-help" className="muted">{t('creative.simulationHelp')}</p>}
          {renderVideo && <p className="muted">{t(reference ? 'creative.referenceVideoHelp' : 'creative.storyboardHelp')}</p>}
          {isOwner && mediaById.get(reference)?.kind === 'upload' && (
            <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => {
              if (!window.confirm(t('creative.removeReferencePrompt'))) return
              void action(async (signal) => {
                await endpoints.deleteAsset(reference, signal)
                if (!signal.aborted) selectAsset('')
              })
            }}>{t('creative.removeReference')}</button>
          )}
          {englishVideoMissing && <p id="creative-english-missing" role="status">{t('creative.englishVideoMissing')}</p>}
          {arabicMissing && planDetails && <p id="creative-arabic-missing" role="status">{t('creative.arabicMissing')}</p>}
          {locale === 'ar-EG' && planDetails?.arabic_copy_source && (
            <p className="muted" role="status">{t(`creative.copySource.${planDetails.arabic_copy_source}`)}</p>
          )}
        </>}
        {pending && <p role="status">{t('common.loading')}</p>}
        {error && <ApiNotice error={error.cause}
          statusKey={error.cause instanceof ApiError && error.cause.status === 429 ? 'creative.limitReached' : undefined}
          fallback={error.fallback ??
            (error.cause instanceof ApiError && error.cause.status === 409 ? 'creative.conflict' : 'creative.failed')} />}
        <h3>{t('creative.jobs')}</h3>
        <ul className="stack" aria-live="polite">
          {jobs.data?.map((job) => <li key={job.id} className="row">
            {job.simulated_image && <strong>{t('creative.simulated')}</strong>}
            <span>{t(`creative.${job.state}`)} · <bdi>{job.locale} / {job.ratio}</bdi>
              {job.duration_seconds != null && <> · {t('creative.videoDuration').replace('{seconds}', String(job.duration_seconds))}</>}
            </span>
            {canEdit && ['queued', 'running'].includes(job.state) && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => void action((signal) => endpoints.cancel(job.id, signal))}>{t('creative.cancel')}</button>
            )}
            {job.error_code === 'arabic_copy_required' && <span>{t('creative.arabicMissing')}</span>}
            {canEdit && job.simulated_image && job.state === 'failed' && job.error_code !== 'arabic_copy_required' &&
              <span>{t('creative.simulationFailed')}</span>}
            {canEdit && job.error_code !== 'arabic_copy_required' && ['failed', 'canceled'].includes(job.state) && (
              <button type="button" className="btn btn-ghost btn-sm" disabled={pending || (job.simulated_image && simulationPending)}
                onClick={() => queueOrRetry(job.id, (key, signal) => endpoints.retry(job.id, key, signal))}>{t('creative.retry')}</button>
            )}
          </li>)}
        </ul>
        {!advancedReview && <p role="status">{t('creative.reviewServerUpdate')}</p>}
        <div className="creative__previews">
          {versions.map((item) => {
            return <article className="card creative__variant" key={item.id} data-ratio={item.ratio}>
              {!advancedReview && assets.isPending
                ? <p role="status">{t('common.loading')}</p>
                : <CreativePreview variant={item} preview={endpoints.preview} />}
              <p>{t(`creative.${item.review_status}`)} · <bdi>{item.locale} / {item.ratio}</bdi></p>
              <p className="muted">{t('creative.plan')} <bdi>{formatPlanRevision(item.plan_revision, revisionNumber, t('creative.planRevisionUnknown'))}</bdi></p>
              {item.source_variant_id && <p className="muted">{t('creative.revisionOf')} <bdi>{item.source_variant_id.slice(0, 8)}</bdi></p>}
              <div className="row">
                {advancedReview && <button type="button" className="btn btn-ghost btn-sm" aria-expanded={inspected === item.id}
                  aria-controls={inspected === item.id ? `creative-inspection-${item.id}` : undefined}
                  onClick={(event) => {
                    inspectionTrigger.current = event.currentTarget
                    inspect(inspected === item.id ? '' : item.id)
                  }}>{t('creative.inspect')}</button>}
                {isOwner && item.media_available && (['approved', 'rejected'] as const).map((decision) => (
                  <button key={decision} type="button" className="btn btn-ghost btn-sm"
                    disabled={pending || item.review_status === decision || item.review_status === 'approved'}
                    onClick={() => void action((signal) => endpoints.review(item, decision, signal))}
                  >{t(decision === 'approved' ? 'det.approve' : 'det.reject')}</button>
                ))}
                {canEdit && item.plan_id && (
                  <button type="button" className="btn btn-ghost btn-sm" disabled={pending} onClick={() => {
                    setRevision(null)
                    reuseSettings(item)
                  }}>{t('creative.useSettings')}</button>
                )}
              </div>
            </article>
          })}
        </div>
        {advancedReview && inspected && <CreativeInspector key={inspected} campaignId={campaign.id} variantId={inspected}
          endpoints={endpoints} canEdit={canEdit} isOwner={isOwner} pending={pending} onClose={() => {
            inspect('')
            inspectionTrigger.current?.focus()
          }}
          onRequest={(item, reason) => action((signal) => endpoints.review(item, 'changes_requested', signal, reason), 'creative.invalidReason')}
          onPrepare={(item, event) => {
            reuseSettings(item)
            setRevision(event)
            planSelector.current?.focus()
          }} />}
        {advancedReview && versions.length > 1 && <CreativeComparison campaignId={campaign.id} variants={versions}
          endpoints={endpoints} />}
      </div>
    </section>
  )
}
