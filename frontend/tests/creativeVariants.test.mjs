import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { createServer } from 'vite'

let vite
let variants
before(async () => {
  vite = await createServer({ server: { middlewareMode: true, ws: false }, appType: 'custom' })
  variants = await vite.ssrLoadModule('/src/utils/creativeVariants.ts')
})
after(async () => vite?.close())

const legacy = { id: 'variant', job_id: 'job', asset_id: 'asset', locale: 'ar-EG', ratio: '9:16', review_status: 'approved', review_version: 1 }
const job = { id: 'job', plan_id: 'plan', duration_seconds: 10 }
const plan = { id: 'plan', revision: 3 }
const asset = { id: 'asset', mime_type: 'video/mp4', width: 396, height: 704, duration_ms: 10000 }

test('simulation labels follow the saved variant or its scoped job, never current plan settings', () => {
  const resolve = (item, jobs) => variants.resolveCreativeVariants([item], new Map(), jobs,
    [{ ...plan, simulated_image_enabled: true }])[0].simulated_image
  const simulated = { ...job, duration_seconds: null, simulated_image: true }
  assert.equal(resolve(legacy, [job]), false)
  assert.equal(resolve(legacy, [simulated]), true)
  assert.equal(resolve({ ...legacy, simulated_image: false }, [simulated]), false)
  assert.equal(resolve({ ...legacy, simulated_image: true }, []), true)
})

test('legacy listings recover trusted media type and plan revision from independent scoped responses', () => {
  const [card] = variants.resolveCreativeVariants([legacy], new Map([['asset', asset]]), [job], [plan])
  assert.equal(card.media_available, true)
  assert.equal(card.mime_type, 'video/mp4')
  assert.equal(card.duration_ms, 10000)
  assert.equal(card.plan_revision, 3)
  assert.equal(card.review_status, 'approved')
  assert.equal(variants.supportsCreativeReview(legacy), false)
})

test('current availability and revision win over stale separate lists', () => {
  const current = { ...legacy, media_available: false, plan_revision: 4, mime_type: 'image/png' }
  const [card] = variants.resolveCreativeVariants([current], new Map([['asset', asset]]), [job], [plan])
  assert.equal(card.media_available, false)
  assert.equal(card.mime_type, 'image/png')
  assert.equal(card.plan_revision, 4)
  assert.equal(variants.supportsCreativeReview(current), true)
})

test('missing media or invalid revisions have safe fallbacks', () => {
  const [card] = variants.resolveCreativeVariants([legacy], new Map(), [], [])
  assert.equal(card.media_available, false)
  assert.equal(card.mime_type, null)
  assert.equal(card.plan_revision, null)
  const arabic = new Intl.NumberFormat('ar-EG')
  for (const bad of [undefined, null, NaN, Infinity, '3', -1, 0, 1.5]) {
    assert.equal(variants.formatPlanRevision(bad, arabic, 'غير متاح'), 'غير متاح')
  }
  assert.equal(variants.formatPlanRevision(3, arabic, 'غير متاح'), '٣')
})
