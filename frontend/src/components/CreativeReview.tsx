import { useEffect, useId, useRef, useState, type Ref } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useAuth } from '../hooks/useAuth'
import { useLanguage } from '../hooks/useLanguage'
import { ApiError } from '../services/api'
import { useTenant } from '../hooks/useBusiness'
import type { CreativeReviewEvent, CreativeScene, CreativeVariant, CreativeVariantDetail } from '../types/api'
import { formatPlanRevision } from '../utils/creativeVariants'
import ApiNotice from './ApiNotice'

type Endpoints = ReturnType<ReturnType<typeof useTenant>['api']['creative']>

export function CreativePreview({ variant, preview, label, player, preload = 'metadata', onSeeked, onPlayable }: {
  variant: CreativeVariant
  preview: Endpoints['preview']
  label?: string
  player?: Ref<HTMLVideoElement>
  preload?: 'none' | 'metadata'
  onSeeked?: (video: HTMLVideoElement) => void
  onPlayable?: (ready: boolean) => void
}) {
  const { t } = useLanguage()
  const [failed, setFailed] = useState(false)
  if (!variant.media_available || failed || (variant.mime_type !== 'image/png' && variant.mime_type !== 'video/mp4')) {
    return <p role="status">{t('creative.mediaUnavailable')}</p>
  }
  return variant.mime_type === 'video/mp4'
    ? <video ref={player} src={preview(variant.asset_id)} aria-label={label ?? t('creative.videoPreview')}
        controls playsInline disablePictureInPicture disableRemotePlayback preload={preload} onLoadedMetadata={() => onPlayable?.(true)}
        onSeeked={(event) => onSeeked?.(event.currentTarget)}
        onError={() => { setFailed(true); onPlayable?.(false) }} width={variant.width} height={variant.height} />
    : <>
        {variant.simulated_image && <strong>{t('creative.simulated')}</strong>}
        <img src={preview(variant.asset_id)} alt={label ?? t('creative.preview')} loading="lazy"
          onError={() => setFailed(true)} width={variant.width} height={variant.height} />
      </>
}

function useReviewFormatting() {
  const { t, lang } = useLanguage()
  const locale = lang === 'ar' ? 'ar-EG' : 'en'
  const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })
  const number = new Intl.NumberFormat(locale)
  const revision = (value: unknown) => formatPlanRevision(value, number, t('creative.planRevisionUnknown'))
  return {
    t, date, revision,
    seconds: (ms: number) => t('creative.seconds').replace('{seconds}', number.format(ms / 1000)),
    label: (version: CreativeVariant) => [t('creative.plan') + ' ' + revision(version.plan_revision),
      version.locale, version.ratio, date.format(new Date(version.created_at)), version.id.slice(0, 8)].join(' · '),
  }
}

function VersionFacts({ version }: { version: CreativeVariantDetail }) {
  const { t, date, seconds, revision } = useReviewFormatting()
  const facts = [
    ['camp.col.language', version.locale], ['creative.ratio', version.ratio], ['creative.plan', revision(version.plan_revision)],
    ['creative.reviewStatus', t(`creative.${version.review_status}`)], ['creative.theme', t(`creative.${version.theme}`)],
  ] as const
  return <>
    <dl className="creative__facts">
      {facts.map(([label, value]) => <div key={label}><dt>{t(label)}</dt><dd><bdi>{value}</bdi></dd></div>)}
      <div><dt>{t('creative.generatedAt')}</dt><dd><time dateTime={version.created_at}>{date.format(new Date(version.created_at))}</time></dd></div>
      {version.duration_ms != null && <div><dt>{t('creative.durationLabel')}</dt><dd>{seconds(version.duration_ms)}</dd></div>}
    </dl>
    <div className="creative__planned-copy" lang={version.locale} dir={version.locale === 'ar-EG' ? 'rtl' : 'ltr'}>
      {version.headline && <p><bdi>{version.headline}</bdi></p>}
      {version.caption && <p><bdi>{version.caption}</bdi></p>}
    </div>
  </>
}

function SceneImage({ scene, preview }: { scene: CreativeScene; preview: Endpoints['preview'] }) {
  const { t } = useLanguage()
  const [failed, setFailed] = useState(false)
  return <div className="creative__scene-image" data-theme={scene.theme}>
    {scene.reference_asset_id && scene.reference_available && !failed
      ? <img src={preview(scene.reference_asset_id)} alt={t('creative.plannedReference')} onError={() => setFailed(true)} loading="lazy" />
      : <div className="creative__scene-palette" role="img" aria-label={t('creative.plannedArtwork')} />}
    {scene.reference_asset_id && (!scene.reference_available || failed) && <p>{t('creative.mediaUnavailable')}</p>}
  </div>
}

export function CreativeInspector({ campaignId, variantId, endpoints, canEdit, isOwner, pending, onClose, onPrepare, onRequest }: {
  campaignId: number
  variantId: string
  endpoints: Endpoints
  canEdit: boolean
  isOwner: boolean
  pending: boolean
  onClose: () => void
  onPrepare: (version: CreativeVariant, event: CreativeReviewEvent) => void
  onRequest: (version: CreativeVariant, reason: string) => Promise<boolean>
}) {
  const { state } = useAuth()
  const player = useRef<HTMLVideoElement>(null)
  const frames = useRef(new Map<number, HTMLCanvasElement>())
  const requestedFrame = useRef<number | null>(null)
  const [captured, setCaptured] = useState<number[]>([])
  const [playable, setPlayable] = useState(false)
  const [before, setBefore] = useState<number>()
  const [request, setRequest] = useState<{ version: CreativeVariant; reason: string } | null>(null)
  const [feedback, setFeedback] = useState(false)
  const title = useRef<HTMLHeadingElement>(null)
  useEffect(() => { title.current?.focus() }, [])
  const heading = useId()
  const reasonId = useId()
  const { t, date, seconds, label } = useReviewFormatting()
  const key = ['creative', campaignId, 'inspect', variantId]
  const version = useQuery({ queryKey: key, queryFn: ({ signal }) => endpoints.variant(variantId, signal), refetchInterval: 8000 })
  const history = useQuery({
    queryKey: [...key, 'history', before], queryFn: ({ signal }) => endpoints.reviewHistory(variantId, before, signal),
    refetchInterval: before === undefined ? 8000 : false,
  })
  const selected = version.data
  function captureFrame(video: HTMLVideoElement) {
    const number = requestedFrame.current
    if (number === null || video.readyState < 2) return
    const frame = frames.current.get(number)
    if (!frame) return
    try {
      const context = frame.getContext('2d')
      if (!context) return
      context.drawImage(video, 0, 0, frame.width, frame.height)
      setCaptured((current) => current.includes(number) ? current : [...current, number])
    } finally {
      requestedFrame.current = null
    }
  }
  return <section id={`creative-inspection-${variantId}`} className="creative__review-section stack" aria-labelledby={heading}>
    <div className="row">
      <h3 ref={title} id={heading} tabIndex={-1}>{t('creative.inspect')}</h3>
      <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>{t('creative.closeInspection')}</button>
    </div>
    {version.isError ? <ApiNotice error={version.error} fallback="creative.mediaUnavailable" /> : !selected
      ? <p role="status">{t('common.loading')}</p> : <>
        <p><bdi>{label(selected)}</bdi></p>
        <div className="creative__review-media">
          <CreativePreview key={selected.asset_id} variant={selected} preview={endpoints.preview} player={player}
            label={t('creative.inspectedPreview')} onSeeked={captureFrame} onPlayable={setPlayable} />
        </div>
        <p className="muted">{t('creative.plannedCopyNote')}</p>
        <VersionFacts version={selected} />
        {selected.scenes.length > 0 && <>
          <h4>{t('creative.storyboard')}</h4>
          <p>{t('creative.storyboardNotice')}</p>
          <ol className="creative__review-grid">
            {selected.scenes.map((scene) => <li key={scene.number} className="card creative__review-item stack">
              <h5>{t('creative.scene').replace('{scene}', String(scene.number))}</h5>
              <SceneImage scene={scene} preview={endpoints.preview} />
              <p>{seconds(scene.duration_ms)}</p>
              <div lang={selected.locale} dir={selected.locale === 'ar-EG' ? 'rtl' : 'ltr'} className="creative__planned-copy">
                <p><strong><bdi>{scene.headline}</bdi></strong></p><p><bdi>{scene.caption}</bdi></p>
              </div>
              <figure hidden={!captured.includes(scene.number) || !selected.media_available || !playable}>
                <canvas ref={(canvas) => {
                  if (canvas) frames.current.set(scene.number, canvas)
                  else frames.current.delete(scene.number)
                }} width={240} height={Math.round(240 * selected.height / selected.width)} role="img"
                  aria-label={t('creative.renderedStill').replace('{scene}', String(scene.number))} />
                <figcaption>{t('creative.renderedStill').replace('{scene}', String(scene.number))}</figcaption>
              </figure>
              {selected.media_available && <button type="button" className="btn btn-ghost btn-sm" disabled={!playable} onClick={() => {
                const video = player.current
                if (!video || video.error) return
                video.pause()
                requestedFrame.current = scene.number
                const time = scene.start_ms / 1000
                if (Math.abs(video.currentTime - time) < 0.001 && video.readyState >= 2) captureFrame(video)
                else video.currentTime = time
                video.focus()
              }}>{t('creative.seekScene').replace('{scene}', String(scene.number))}</button>}
            </li>)}
          </ol>
        </>}
        {isOwner && !request && <div><button type="button" className="btn btn-ghost" disabled={pending} onClick={() => {
          setFeedback(false)
          setRequest({ version: selected, reason: '' })
        }}>{t('creative.requestChanges')}</button></div>}
        {isOwner && request && <form className="stack" onSubmit={async (event) => {
          event.preventDefault()
          if (!request.reason.trim() || request.version.review_version !== selected.review_version) return
          if (await onRequest(request.version, request.reason.trim())) {
            setRequest(null)
            setBefore(undefined)
            setFeedback(true)
          }
        }}>
          <div className="field">
            <label htmlFor={reasonId}>{t('creative.revisionReason')}</label>
            <textarea id={reasonId} className="textarea" dir="auto" required maxLength={500} value={request.reason}
              onChange={(event) => setRequest({ ...request, reason: event.target.value })} />
          </div>
          {request.version.review_version !== selected.review_version && <p role="alert">{t('creative.conflict')}</p>}
          <div className="row">
            <button type="submit" className="btn btn-gold" disabled={pending || !request.reason.trim()
              || request.version.review_version !== selected.review_version}>{t('creative.saveRequest')}</button>
            <button type="button" className="btn btn-ghost" disabled={pending} onClick={() => setRequest(null)}>{t('creative.cancel')}</button>
          </div>
        </form>}
        {feedback && <p role="status">{t('creative.requestSaved')}</p>}
        <h4>{t('creative.reviewHistory')}</h4>
        {history.isError ? <ApiNotice error={history.error} fallback="creative.failed" /> : !history.data
          ? <p role="status">{t('common.loading')}</p> : <>
            {!history.data.length && <p>{t('creative.noReviewEvents')}</p>}
            <ol className="stack creative__events">
              {history.data.map((event) => <li key={event.id}>
                <p><strong>{t(`creative.${event.decision}`)}</strong> · <time dateTime={event.created_at}>{date.format(new Date(event.created_at))}</time></p>
                <p>{state.status === 'signedIn' && event.actor_id === state.session.user.id ? t('creative.you')
                  : <>{t('creative.reviewer')} <bdi>{event.actor_id.slice(0, 8)}</bdi></>}</p>
                {event.historical && <p className="muted">{t('creative.historicalDecision')}</p>}
                {event.reason && <p className="creative__review-reason" dir="auto">{event.reason}</p>}
                {canEdit && event.decision === 'changes_requested' && <button type="button" className="btn btn-ghost btn-sm"
                  disabled={pending} onClick={() => onPrepare(selected, event)}>{t('creative.prepareRevision')}</button>}
              </li>)}
            </ol>
            <div className="row">
              {history.data.length === 30 && <button type="button" className="btn btn-ghost btn-sm"
                onClick={() => setBefore(history.data.at(-1)?.version)}>{t('creative.earlierDecisions')}</button>}
              {before !== undefined && <button type="button" className="btn btn-ghost btn-sm"
                onClick={() => setBefore(undefined)}>{t('creative.latestDecisions')}</button>}
            </div>
          </>}
      </>}
  </section>
}

export function CreativeComparison({ campaignId, variants, endpoints }: {
  campaignId: number; variants: CreativeVariant[]; endpoints: Endpoints
}) {
  const { t, label } = useReviewFormatting()
  const [leftId, setLeft] = useState('')
  const [rightId, setRight] = useState('')
  const id = useId()
  const left = variants.find((item) => item.id === leftId)
  const peers = variants.filter((item) => item.id !== leftId && item.mime_type === left?.mime_type)
  const right = peers.find((item) => item.id === rightId)
  const comparison = useQuery({
    queryKey: ['creative', campaignId, 'compare', left?.id, right?.id], enabled: !!left && !!right,
    queryFn: ({ signal }) => endpoints.compare(leftId, rightId, signal), refetchInterval: 8000,
  })
  return <section className="creative__review-section stack" aria-labelledby={id}>
    <h3 id={id}>{t('creative.compare')}</h3>
    <p>{t('creative.compareHelp')}</p>
    <div className="creative__review-grid">
      <div className="field">
        <label htmlFor={`${id}-left`}>{t('creative.versionA')}</label>
        <select id={`${id}-left`} className="select" value={left?.id ?? ''} onChange={(event) => {
          setLeft(event.target.value)
          setRight('')
        }}>
          <option value="">{t('creative.chooseVersion')}</option>
          {variants.map((item) => <option key={item.id} value={item.id}>{label(item)}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor={`${id}-right`}>{t('creative.versionB')}</label>
        <select id={`${id}-right`} className="select" value={right?.id ?? ''} disabled={!peers.length}
          onChange={(event) => setRight(event.target.value)}>
          <option value="">{t('creative.chooseVersion')}</option>
          {peers.map((item) => <option key={item.id} value={item.id}>{label(item)}</option>)}
        </select>
      </div>
    </div>
    {left && right && comparison.isPending && <p role="status">{t('common.loading')}</p>}
    {comparison.isError && <ApiNotice error={comparison.error} fallback={
      comparison.error instanceof ApiError && comparison.error.status === 422 ? 'creative.compareHelp' : 'creative.mediaUnavailable'
    } />}
    {!comparison.isError && comparison.data && <>
      <div className="creative__review-grid">
        {(['left', 'right'] as const).map((side) => {
          const version = comparison.data[side]
          const name = t(side === 'left' ? 'creative.versionA' : 'creative.versionB')
          return <article key={version.id} className="card creative__review-item stack">
            <h4>{name}</h4>
            <div className="creative__review-media">
              <CreativePreview variant={version} preview={endpoints.preview} label={name} preload="none" />
            </div>
            <p className="muted">{t('creative.plannedCopyNote')}</p>
            <VersionFacts version={version} />
          </article>
        })}
      </div>
      <h4>{t('creative.differences')}</h4>
      {comparison.data.changes.length ? <ul>{comparison.data.changes.map((field) => <li key={field}>{t(`creative.diff.${field}`)}</li>)}</ul>
        : <p>{t('creative.noDifferences')}</p>}
    </>}
  </section>
}
