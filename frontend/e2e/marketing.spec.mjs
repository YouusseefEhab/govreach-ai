import { expect, test } from '@playwright/test'
import { writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const campaignsPath = '/api/v1/campaigns'
const generationPath = /\/api\/v1\/campaigns\/\d+\/generate-text$/
const token = process.env.MARKETPILOT_E2E_TOKEN

async function testStatus(request) {
  const response = await request.get('/__e2e/status', {
    headers: { 'X-MarketPilot-E2E': token },
  })
  expect(response.ok()).toBe(true)
  const status = await response.json()
  expect(status.database).toBe('marketpilot_integration_test')
  expect(status.schema).toMatch(/^marketpilot_it_[a-f0-9]{32}$/)
  expect(status.provider).toBe('fake')
  expect(status.mail).toBe('fake')
  return status
}

test.beforeEach(async ({ context, request, baseURL }) => {
  await testStatus(request)
  await context.route('**/*', (route) =>
    new URL(route.request().url()).origin === baseURL ? route.continue() : route.abort())
})

const button = (page, name) => page.getByRole('button', { name, exact: true })
const packages = (page) => page.locator('.pkg')
const override = (page) => page.getByLabel('Audience override (optional)')
const campaignPath = (page) => campaignsPath + '/' + new URL(page.url()).pathname.split('/').at(-1)
const browserPassword = 'synthetic browser test passphrase'
const address = (name) => name + '@browser.example.test'

async function signIn(page, user = 'owner', password = browserPassword) {
  await page.goto('/login')
  await page.getByLabel('Email address').fill(address(user))
  await page.getByLabel('Password', { exact: true }).fill(password)
  const [response] = await Promise.all([
    responseFor(page, 'POST', '/api/v1/auth/login'),
    button(page, 'Sign in').click(),
  ])
  expect(response.status()).toBe(200)
  expect(await response.headerValue('set-cookie')).toMatch(/HttpOnly.*SameSite=lax.*Secure/i)
  expect(await page.evaluate(() => document.cookie)).not.toMatch(/session/i)
  await expect(button(page, 'Sign out')).toBeVisible()
  await page.getByRole('link', { name: 'Businesses', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Businesses', exact: true })).toBeVisible()
}

async function selectBusiness(page, name = 'Shared Bakery', role = 'Owner') {
  await page.getByLabel('Business', { exact: true }).selectOption({ label: `${name} · ${role}` })
  if (new URL(page.url()).pathname === '/businesses') {
    await page.getByRole('main').getByRole('link', { name: 'Campaigns', exact: true }).click()
  }
  await expect(page).toHaveURL(/\/campaigns$/)
}

async function tenantHeaders(page) {
  const response = await page.request.get('/api/v1/auth/me')
  expect(response.status()).toBe(200)
  const { csrf_token } = await response.json()
  return {
    'X-Business-ID': await page.getByLabel('Business', { exact: true }).inputValue(),
    'X-CSRF-Token': csrf_token,
    Origin: new URL(page.url()).origin,
  }
}

async function signOut(page) {
  const [response] = await Promise.all([
    responseFor(page, 'POST', '/api/v1/auth/logout'),
    button(page, 'Sign out').click(),
  ])
  expect(response.status()).toBe(204)
  await expect(page).toHaveURL(/\/login$/)
}

function responseFor(page, method, path) {
  return page.waitForResponse((response) => {
    const pathname = new URL(response.url()).pathname
    return response.request().method() === method &&
      (typeof path === 'string' ? pathname === path : path.test(pathname))
  })
}

async function createCampaign(page, title, marketing = true) {
  await page.goto('/campaigns/new')
  await expect(page.getByLabel('Campaign type')).toHaveValue('marketing')
  if (!marketing) await page.getByLabel('Campaign type').selectOption('traffic_safety')
  await page.getByLabel('Campaign title').fill(title)
  await page.getByLabel('Objective', { exact: true }).fill(
    marketing ? 'Grow weekend pickup orders' : 'Encourage seat belt use',
  )
  if (marketing) {
    await page.getByLabel('Business name').fill('Cairo Bakery')
    await page.getByLabel('Offer summary').fill('Assorted pastry box for weekend pickup')
    await page.getByLabel('Target audience').fill('Local families')
    await page.getByLabel('Budget amount (optional)').fill('1200.50')
    await page.getByLabel('Currency', { exact: true }).selectOption('EGP')
    await page.getByRole('checkbox', { name: 'Email' }).check()
  }
  const [response] = await Promise.all([
    responseFor(page, 'POST', campaignsPath),
    button(page, 'Create campaign').click(),
  ])
  expect(response.status()).toBe(201)
  if (!marketing) expect(response.request().postDataJSON()).not.toHaveProperty('campaign_type')
  await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible()
}

async function generate(page, action, body, status = 201) {
  const [response] = await Promise.all([responseFor(page, 'POST', generationPath), action()])
  expect(response.request().postDataJSON()).toEqual(body)
  expect(response.status()).toBe(status)
  return response.json()
}

async function savedHistory(page) {
  const response = await page.request.get(campaignPath(page) + '/contents', { headers: await tenantHeaders(page) })
  expect(response.ok()).toBe(true)
  return response.json()
}

test('creative fixture, worker-rendered Arabic draft, and owner review stay private', async ({ page, request }) => {
  const diagnostics = []
  const record = (entry) => { if (diagnostics.length < 48) diagnostics.push(entry) }
  const endpoint = (url) => new URL(url).pathname.match(/\/creative-(plans|uploads|assets|jobs|variants)(?:\/|$)/)?.[1]
  const postUploadReads = new WeakSet()
  let planSaved = false
  let uploadAccepted = false
  let uploadRequests = 0
  page.on('request', (request) => {
    const route = endpoint(request.url())
    if (route === 'uploads') uploadRequests++
    if (uploadAccepted && route === 'assets' && request.method() === 'GET') postUploadReads.add(request)
  })
  page.on('response', (response) => {
    const route = endpoint(response.url())
    const method = response.request().method()
    const status = response.status()
    if (method === 'POST' && status === 201) {
      if (route === 'plans') planSaved = true
      if (route === 'uploads') uploadAccepted = true
    }
    if (route) record({ route, method, status })
  })
  page.on('requestfailed', (request) => {
    const route = endpoint(request.url())
    if (route) record({ route, method: request.method(), event: 'request_failed' })
  })
  page.on('console', (message) => { if (message.type() === 'error') record({ event: 'browser_console_error' }) })
  page.on('pageerror', () => record({ event: 'uncaught_browser_error' }))

  try {
    await signIn(page, 'creative-owner')
    await selectBusiness(page)
    await createCampaign(page, 'Synthetic creative browser fixture')
    const campaign = campaignPath(page)
    const plansPath = campaign + '/creative-plans'
    const uploadsPath = campaign + '/creative-uploads'
    const assetsPath = campaign + '/creative-assets'
    const jobsPath = campaign + '/creative-jobs'
    const fixture = fileURLToPath(new URL('../../backend/app/creative_fixtures/demo.png', import.meta.url))
    await button(page, 'Creative').click()
    const file = page.getByLabel('Upload demo fixture')
    const reference = page.getByLabel('Reference image')
    await expect(file).toBeEnabled()
    await page.getByLabel('Arabic headline').fill('معجنات Cairo 24')
    await page.getByLabel('Arabic description').fill('استلم علبة المعجنات (الجمعة)، الساعة ١٢!')

    // The saved plan can render while the plan action is still refreshing the asset list. The upload
    // input must stay disabled, and setInputFiles does not wait for it to be enabled.
    const refetchStarted = Promise.withResolvers()
    const finishRefetch = Promise.withResolvers()
    const assetUrl = (url) => url.pathname === assetsPath
    let held = false
    const holdAssetRefetch = async (route) => {
      if (!held && planSaved && route.request().method() === 'GET') {
        held = true
        refetchStarted.resolve()
        await finishRefetch.promise
      }
      await route.fallback()
    }
    await page.route(assetUrl, holdAssetRefetch)
    try {
      const [saved] = await Promise.all([
        responseFor(page, 'POST', plansPath), button(page, 'Save creative plan').click(),
      ])
      expect(saved.status(), 'Save creative plan').toBe(201)
      expect((await saved.json()).arabic_copy_source).toBe('editor')
      await expect(page.getByLabel('Plan revision')).toHaveValue(/^[0-9a-f-]{36}$/)
      await refetchStarted.promise
      await expect(file).toBeDisabled()
      await file.setInputFiles(fixture)
      await expect(reference).toHaveValue('')
      expect(uploadRequests, 'A file set during the pending plan action sends no upload').toBe(0)
      await file.setInputFiles([])
    } finally {
      finishRefetch.resolve()
    }

    await expect(file).toBeEnabled()
    const headers = await tenantHeaders(page)
    const beforeUpload = await page.request.get(assetsPath, { headers })
    expect(beforeUpload.status()).toBe(200)
    expect(await beforeUpload.json()).toEqual([])
    const uploaded = responseFor(page, 'POST', uploadsPath)
    const assetRefresh = page.waitForResponse((response) =>
      postUploadReads.has(response.request()) && new URL(response.url()).pathname === assetsPath && response.ok())
    // If the POST fails, the ready-list waiter is still active until the page closes.
    void assetRefresh.catch(() => {})
    await file.setInputFiles(fixture)
    const upload = await uploaded
    expect(upload.status(), 'Normalize and publish the fixture').toBe(201)
    await assetRefresh
    const readyAssets = await page.request.get(assetsPath, { headers })
    expect(readyAssets.status()).toBe(200)
    const listed = await readyAssets.json()
    expect(listed).toHaveLength(1)
    const [asset] = listed
    expect(asset).toMatchObject({ kind: 'upload', mime_type: 'image/png', width: 96, height: 64 })
    record({ event: 'normalized_asset_listed' })
    await expect(reference).toHaveValue(asset.id)
    expect(uploadRequests).toBe(1)

    const sourceMedia = '/api/v1/businesses/' + headers['X-Business-ID'] + '/creative-assets/' + asset.id + '/media'
    const readyMedia = await page.request.head(sourceMedia)
    record({ event: 'normalized_media_head', status: readyMedia.status() })
    expect(readyMedia.status()).toBe(200)
    expect(readyMedia.headers()['content-type']).toBe('image/png')

    await page.getByLabel('Language', { exact: true }).selectOption('ar-EG')
    await page.getByLabel('Aspect ratio').selectOption('9:16')
    const [admitted] = await Promise.all([
      responseFor(page, 'POST', jobsPath), button(page, 'Queue image').click(),
    ])
    expect(admitted.status(), 'Queue image using the normalized asset').toBe(202)
    expect(admitted.request().postDataJSON().input_asset_id).toBe(asset.id)
    const jobList = await page.request.get(jobsPath, { headers })
    expect(jobList.status()).toBe(200)
    const jobs = await jobList.json()
    expect(jobs).toHaveLength(1)
    const [job] = jobs
    await expect(page.getByText('Queued', { exact: false })).toBeVisible()
    const worked = await request.post('/__e2e/creative/step', { headers: { 'X-MarketPilot-E2E': token } })
    record({ event: 'worker_step', status: worked.status() })
    const result = await page.request.get(jobsPath + '/' + job.id, { headers })
    record({ event: 'worker_job_status', status: result.status() })
    expect(result.status()).toBe(200)
    const { state, error_code: errorCode } = await result.json()
    record({
      state: ['queued', 'running', 'completed', 'failed', 'canceled', 'ambiguous'].includes(state) ? state : 'unknown',
      errorCode: ['worker_lost', 'render_failed', 'access_ended'].includes(errorCode) ? errorCode : null,
    })
    expect(worked.status()).toBe(200)
    expect((await worked.json()).processed).toBe(true)
    expect(state).toBe('completed')

    const preview = page.getByRole('img', { name: 'Synthetic promotional image preview' })
    const card = page.locator('.creative__variant').filter({ has: page.locator('img') })
    await expect(preview).toBeVisible({ timeout: 14_000 })
    await expect.poll(() => preview.evaluate((image) => image.naturalHeight)).toBe(960)
    const media = await preview.getAttribute('src')
    const [reviewed] = await Promise.all([
      responseFor(page, 'PATCH', /\/creative-variants\/[^/]+\/review$/), button(page, 'Approve').click(),
    ])
    expect(reviewed.status(), 'Approve the completed draft').toBe(200)
    await expect(card.getByText(/^Approved\s*·/)).toBeVisible()
    expect((await request.get(media)).status()).toBe(401)
    await page.setViewportSize({ width: 320, height: 720 })
    await button(page, 'ع').click()
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
    await expect(page.getByLabel('العنوان بالعربية')).toHaveAttribute('dir', 'rtl')
    const arabicPreview = page.getByRole('img', { name: 'معاينة صورة ترويجية تجريبية' })
    await expect(arabicPreview).toBeVisible()
    const boxes = await arabicPreview.evaluate((image) => {
      const img = image.getBoundingClientRect()
      const card = image.closest('article').getBoundingClientRect()
      const previews = image.closest('.creative__previews').getBoundingClientRect()
      return { width: img.width, height: img.height, cardWidth: card.width, available: previews.width,
        centerOffset: Math.abs(img.left + img.width / 2 - previews.left - previews.width / 2) }
    })
    expect(boxes.width / boxes.height).toBeCloseTo(9 / 16, 2)
    expect(boxes.cardWidth - boxes.width).toBeLessThan(36)
    expect(boxes.cardWidth).toBeLessThanOrEqual(boxes.available)
    expect(boxes.centerOffset).toBeLessThan(2)
    const inspect = card.getByRole('button', { name: 'فحص الإصدار', exact: true })
    await inspect.focus()
    await expect(inspect).toBeFocused()
    await button(page, 'EN').click()
    await signOut(page)
    await expect(preview).toHaveCount(0)
  } catch (error) {
    console.error('Creative browser diagnostics', JSON.stringify({ uploadRequests, diagnostics }))
    throw error
  }
})

test('simulated AI image stays private through cancellation, failure, retry and review', { tag: '@image-demo' }, async ({ page, request }) => {
  await signIn(page, 'creative-owner')
  await selectBusiness(page)
  await createCampaign(page, 'Synthetic image simulation')
  const path = new URL(page.url()).pathname
  const jobs = campaignPath(page) + '/creative-jobs'
  await button(page, 'Creative').click()
  await button(page, 'Save creative plan').click()
  const generateImage = button(page, 'Generate AI Image')
  await expect(generateImage).toBeEnabled()
  await expect(generateImage).toHaveAccessibleDescription(/without running Stable Diffusion/)
  const submissions = []
  page.on('request', (req) => {
    if (req.method() === 'POST' && new URL(req.url()).pathname === jobs) submissions.push(req.postDataJSON())
  })
  const [queued] = await Promise.all([
    responseFor(page, 'POST', jobs),
    generateImage.evaluate((element) => { element.form.requestSubmit(); element.form.requestSubmit() }),
  ])
  expect(queued.status()).toBe(202)
  const job = await queued.json()
  expect(job).toMatchObject({ state: 'queued', simulated_image: true })
  const rows = page.locator('.creative li').filter({ hasText: 'Simulated AI image' })
  await expect(rows).toHaveCount(1)
  await expect(generateImage).toBeDisabled()
  expect(submissions).toEqual([{ plan_id: job.plan_id, locale: 'en', ratio: '1:1' }])
  await button(rows, 'Cancel').click()
  await expect(rows).toContainText('Canceled')
  const retry = async (row) => {
    const [response] = await Promise.all([responseFor(page, 'POST', /\/creative-jobs\/[^/]+\/retry$/), button(row, 'Retry').click()])
    expect(response.status()).toBe(202)
    expect(await response.json()).toMatchObject({ simulated_image: true, state: 'queued' })
    await expect(rows.first()).toContainText('Queued')
  }
  const step = async (suffix = '') => {
    const response = await request.post('/__e2e/creative/step' + suffix, { headers: { 'X-MarketPilot-E2E': token } })
    expect(await response.json()).toEqual({ processed: true })
  }
  await retry(rows)
  await step('?simulate=image-failure')
  await expect(rows.first()).toContainText('The simulation failed. No draft was saved.')
  const card = page.locator('.creative__variant')
  await expect(card).toHaveCount(0)
  await retry(rows.first())
  await step()
  await expect(rows.first()).toContainText('Completed')
  await expect(card).toContainText('Simulated AI image')
  await expect(card).toContainText('Draft')
  const preview = card.getByRole('img')
  await expect.poll(() => preview.evaluate((image) => image.naturalWidth)).toBeGreaterThan(0)
  const media = await preview.getAttribute('src')
  expect(media).toMatch(/^\/api\/v1\/businesses\/[^/]+\/creative-assets\/[^/]+\/media$/)
  expect((await request.get(media)).status()).toBe(401)
  await button(card, 'Reject').click()
  await expect(card).toContainText('Rejected')
  await signOut(page)
  await signIn(page, 'viewer')
  await page.goto(path)
  await button(page, 'Creative').click()
  await expect(card).toContainText('Simulated AI image')
  await expect(card).toContainText('Rejected')
  for (const control of ['Generate AI Image', 'Approve', 'Reject', 'Retry']) await expect(button(page, control)).toHaveCount(0)
  const denied = await page.request.post(jobs, {
    headers: { ...await tenantHeaders(page), 'Idempotency-Key': crypto.randomUUID() }, data: submissions[0],
  })
  expect(denied.status()).toBe(403)
  await signOut(page)
  await signIn(page, 'other')
  expect((await page.request.get(media)).status()).toBe(404)
  await selectBusiness(page, 'Private Workshop')
  await createCampaign(page, 'Synthetic template only')
  await button(page, 'Creative').click()
  await button(page, 'Save creative plan').click()
  await expect(button(page, 'Queue image')).toBeEnabled()
  await expect(generateImage).toHaveCount(0)
})

test('Arabic image queues only when the selected plan has Arabic copy', { tag: '@image-demo' }, async ({ page }) => {
  await signIn(page, 'creative-owner')
  await selectBusiness(page)
  await createCampaign(page, 'Synthetic approved Arabic copy')
  const campaign = campaignPath(page)
  const plans = campaign + '/creative-plans'
  const headers = await tenantHeaders(page)
  await button(page, 'Creative').click()
  const savePlan = async () => {
    const [saved] = await Promise.all([responseFor(page, 'POST', plans), button(page, 'Save creative plan').click()])
    expect(saved.status()).toBe(201)
    return saved.json()
  }
  const original = await savePlan()
  expect(original.arabic_copy_source).toBeNull()
  await page.getByLabel('Language', { exact: true }).selectOption('ar-EG')
  await expect(button(page, 'Generate AI Image')).toBeDisabled()
  await expect(page.getByText('Save a new plan with an Arabic headline and description', { exact: false })).toBeVisible()
  await page.getByLabel('Language', { exact: true }).selectOption('en')
  await expect(button(page, 'Generate AI Image')).toBeEnabled()

  const generation = await page.request.post(campaign + '/generate-text', { headers, data: {} })
  expect(generation.status()).toBe(201)
  const arabic = (await generation.json()).contents.find((item) => item.language === 'arabic')
  const review = await page.request.patch('/api/v1/contents/' + arabic.id, { headers, data: { review_status: 'approved' } })
  expect(review.status()).toBe(200)
  const localized = await savePlan()
  expect(localized.arabic_copy_source).toBe('approved')
  await page.getByLabel('Language', { exact: true }).selectOption('ar-EG')
  await expect(page.getByText('This plan uses owner-approved Arabic campaign text.')).toBeVisible()
  await button(page, 'ع').click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  const [queued] = await Promise.all([responseFor(page, 'POST', campaign + '/creative-jobs'), button(page, 'إنشاء صورة بالذكاء الاصطناعي').click()])
  expect(queued.status()).toBe(202)
  const { id } = await queued.json()
  const diagnostics = { 'X-MarketPilot-E2E': token }
  const step = await page.request.post('/__e2e/creative/step', { headers: diagnostics })
  expect(await step.json()).toEqual({ processed: true })
  const slot = await page.request.get('/__e2e/creative/local-image?job=' + id, { headers: diagnostics })
  expect(await slot.json()).toEqual({ profiled: true, released: true })
  const card = page.locator('.creative__variant')
  const preview = card.getByRole('img')
  await expect(preview).toBeVisible()
  await expect.poll(() => preview.evaluate((element) => element.naturalWidth)).toBeGreaterThan(0)
  await expect(card).toContainText('صورة بمحاكاة الذكاء الاصطناعي')
  await button(page, 'EN').click()
  await card.getByRole('button', { name: 'Approve', exact: true }).click()
  await expect(card.getByText(/^Approved\s*·/)).toBeVisible()
  await page.getByLabel('Plan revision').selectOption(original.id)
  await expect(button(page, 'Generate AI Image')).toBeDisabled()
})

async function useLegacyCreativeList(page) {
  await page.route(/\/creative-variants$/, async (route) => {
    const response = await route.fetch({ maxRedirects: 0 })
    if (!response.ok()) return route.fulfill({ response })
    const rows = await response.json()
    await route.fulfill({ response, json: rows.map(({ id, asset_id, job_id, review_status, review_version, created_at, locale, ratio }) =>
      ({ id, asset_id, job_id, review_status, review_version, created_at, locale, ratio })) })
  })
  await page.reload()
  await button(page, 'Creative').click()
  await expect(page.getByText('Advanced review requires the current backend.', { exact: false })).toBeVisible()
  await expect(button(page, 'Inspect version')).toHaveCount(0)
}

test('approved campaign copy and image lead to a separate private video review', async ({ page, request }, info) => {
  test.skip(process.env.MARKETPILOT_TEST_VIDEO !== '1', 'requires the pinned FFmpeg sandbox')
  test.setTimeout(90_000)
  await signIn(page, 'creative-owner')
  await selectBusiness(page)
  await createCampaign(page, 'Weekend pastry pickup')
  await generate(page, () => button(page, 'Generate draft').click(), {})
  const english = page.locator('.pkg[dir="ltr"]')
  await button(english, 'Approve').click()
  await expect(english.getByText('Approved', { exact: true })).toBeVisible()
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }))
  await page.screenshot({ fullPage: true, path: info.outputPath('01-synthetic-campaign.png') })
  await button(page, 'Creative').click()
  const campaign = campaignPath(page)
  const [plan] = await Promise.all([
    responseFor(page, 'POST', campaign + '/creative-plans'), button(page, 'Save creative plan').click(),
  ])
  expect((await plan.json()).english_video_copy_available).toBe(true)
  async function render(action) {
    const [queued] = await Promise.all([responseFor(page, 'POST', campaign + '/creative-jobs'), button(page, action).click()])
    expect(queued.status()).toBe(202)
    const step = await request.post('/__e2e/creative/step', { headers: { 'X-MarketPilot-E2E': token } })
    expect(await step.json()).toMatchObject({ processed: true })
    return queued.request().postDataJSON()
  }
  await render('Generate AI Image')
  const image = page.locator('.creative__variant').filter({ has: page.locator('img') })
  await expect(image).toContainText('Simulated AI image', { timeout: 12_000 })
  await expect(image).toContainText('Draft')
  await expect.poll(() => image.locator('img').evaluate((img) => img.naturalWidth)).toBeGreaterThan(0)
  const asset = (await image.locator('img').getAttribute('src')).split('/').at(-2)
  await image.screenshot({ path: info.outputPath('02-simulated-image.png') })
  await button(image, 'Approve').click()
  await expect(image).toContainText('Approved')
  await page.getByLabel('Creative format').selectOption('video')
  await page.getByLabel('Duration (seconds)').fill('10')
  await page.getByLabel('Reference image').selectOption(asset)
  expect(await render('Queue video')).toMatchObject({ input_asset_id: asset, duration_seconds: 10 })
  const movie = page.locator('.creative__variant').filter({ has: page.locator('video') })
  await expect(movie).toContainText('Draft', { timeout: 12_000 })
  const video = movie.locator('video')
  await expect.poll(() => video.evaluate((v) => v.duration)).toBe(10)
  await video.scrollIntoViewIfNeeded()
  await video.evaluate((v) => { v.currentTime = 6; return v.play() })
  await expect.poll(() => video.evaluate((v) => !v.seeking && v.currentTime >= 7)).toBe(true)
  await video.evaluate((v) => v.pause())
  const url = await video.getAttribute('src')
  expect((await request.get(url)).status()).toBe(401)
  const media = await page.request.get(url)
  expect(media.status()).toBe(200)
  expect(media.headers()).toMatchObject({ 'content-type': 'video/mp4', 'cache-control': 'no-store' })
  await writeFile(info.outputPath('synthetic-reference-video.mp4'), await media.body())
  await movie.screenshot({ path: info.outputPath('03-video-draft.png') })
  await button(movie, 'Approve').click()
  await expect(movie).toContainText('Approved')
  await expect(image).toContainText('Approved')
  await page.locator('.creative__previews').screenshot({ path: info.outputPath('04-test-owner-review.png') })
  await signOut(page)
  expect((await page.request.get(url)).status()).toBe(401)
})

test('Arabic synthetic video plays and seeks over private HTTPS ranges', async ({ page, request }) => {
  test.skip(process.env.MARKETPILOT_TEST_VIDEO !== '1', 'requires the pinned FFmpeg sandbox')
  await signIn(page, 'creative-owner')
  await selectBusiness(page)
  await createCampaign(page, 'Synthetic browser video')
  const campaign = campaignPath(page)
  const jobs = campaign + '/creative-jobs'
  const headers = await tenantHeaders(page)
  await button(page, 'Creative').click()
  await page.getByLabel('Arabic headline').fill('معجنات Cairo 24')
  await page.getByLabel('Arabic description').fill('استلم علبة المعجنات (الجمعة)، الساعة ١٢!')
  const [saved] = await Promise.all([
    responseFor(page, 'POST', campaign + '/creative-plans'), button(page, 'Save creative plan').click(),
  ])
  expect(saved.status()).toBe(201)
  await page.getByLabel('Creative format').selectOption('video')
  await expect(button(page, 'Queue video')).toBeDisabled()
  await page.getByLabel('English video headline').fill('Weekend pastries')
  await page.getByLabel('English video description').fill('Pick up a pastry box from Cairo Bakery this weekend.')
  const [reviewedCopy] = await Promise.all([
    responseFor(page, 'POST', campaign + '/creative-plans'), button(page, 'Save creative plan').click(),
  ])
  expect(reviewedCopy.status()).toBe(201)
  expect((await reviewedCopy.json()).english_video_copy_available).toBe(true)
  await expect(button(page, 'Queue video')).toBeEnabled()
  await page.getByLabel('Language', { exact: true }).selectOption('ar-EG')
  await page.getByLabel('Aspect ratio').selectOption('9:16')
  await page.getByLabel('Duration (seconds)').fill('10')
  const [admitted] = await Promise.all([responseFor(page, 'POST', jobs), button(page, 'Queue video').click()])
  expect(admitted.status()).toBe(202)
  expect(admitted.request().postDataJSON()).toMatchObject({ duration_seconds: 10, locale: 'ar-EG', ratio: '9:16' })
  const job = await admitted.json()
  const worked = await request.post('/__e2e/creative/step', { headers: { 'X-MarketPilot-E2E': token } })
  expect(worked.ok()).toBe(true)
  const finished = await page.request.get(jobs + '/' + job.id, { headers })
  expect(await finished.json()).toMatchObject({ state: 'completed' })
  const preview = page.getByLabel('Silent synthetic video preview')
  await expect(preview).toBeVisible({ timeout: 12_000 })
  await expect.poll(() => preview.evaluate((video) => video.duration)).toBe(10)
  const measured = await preview.evaluate((video) => ({ width: video.videoWidth, height: video.videoHeight }))
  expect(measured).toEqual({ width: 396, height: 704 })
  await preview.evaluate((video) => { video.currentTime = 4 })
  await expect.poll(() => preview.evaluate((video) => !video.seeking && video.currentTime >= 3.9)).toBe(true)
  const url = await preview.getAttribute('src')
  const partial = await page.request.get(url, { headers: { Range: 'bytes=0-31' } })
  expect(partial.status()).toBe(206)
  expect(partial.headers()['content-type']).toBe('video/mp4')
  expect(partial.headers()['cache-control']).toBe('no-store')
  expect((await request.get(url, { headers: { Range: 'bytes=0-31' } })).status()).toBe(401)
  const [reviewed] = await Promise.all([
    responseFor(page, 'PATCH', /\/creative-variants\/[^/]+\/review$/), button(page, 'Approve').click(),
  ])
  expect(reviewed.status()).toBe(200)
  await button(page, 'Inspect version').click()
  const inspector = page.getByRole('region', { name: 'Inspect version' })
  await expect(inspector.getByRole('heading', { name: 'Storyboard' })).toBeVisible()
  await expect(inspector.getByRole('heading', { name: 'Scene 2' })).toBeVisible()
  const seek = button(page, 'Seek to scene 2')
  await expect(seek).toBeEnabled()
  await seek.focus()
  await page.keyboard.press('Enter')
  await expect(inspector.getByRole('img', { name: 'Rendered still from scene 2' })).toBeVisible()
  const inspectedOutput = inspector.getByLabel('Inspected creative output')
  await expect(inspectedOutput).toBeFocused()
  expect(await inspectedOutput.evaluate((video) => video.paused && video.currentTime >= 4.9)).toBe(true)
  await button(page, 'ع').click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  const arabicInspector = page.getByRole('region', { name: 'فحص الإصدار' })
  await expect(arabicInspector.getByRole('heading', { name: 'المشهد 2' })).toBeVisible()
  await expect(arabicInspector.locator('[lang="ar-EG"][dir="rtl"]').last()).toContainText('Cairo 24')
  await button(page, 'EN').click()
  await useLegacyCreativeList(page)
  await expect.poll(() => preview.evaluate((video) => video.duration)).toBe(10)
  const retainedCard = page.locator('.creative__variant')
  await expect(retainedCard.getByText(/^Approved\s*·/)).toBeVisible()
  await expect(retainedCard.getByText('Plan revision 2', { exact: true })).toBeVisible()
  await signOut(page)
  await expect(preview).toHaveCount(0)
})

async function retryContainerDraft(page, request, campaign, headers) {
  const jobs = campaign + '/creative-jobs'
  await button(page, 'Creative').click()
  await page.getByLabel('Arabic headline').fill('معجنات Cairo 24')
  await page.getByLabel('Arabic description').fill('استلم علبة المعجنات يوم الجمعة.')
  await button(page, 'Save creative plan').click()
  const generate = button(page, 'Generate AI Image')
  await expect(generate).toBeEnabled()
  const plan = await page.getByLabel('Plan revision').inputValue()
  const input = { plan_id: plan, locale: 'en', ratio: '1:1' }
  const unsigned = { 'X-Business-ID': headers['X-Business-ID'], Origin: headers.Origin, 'Idempotency-Key': crypto.randomUUID() }
  expect((await request.post(jobs, { headers: unsigned, data: input })).status()).toBe(401)
  expect((await page.request.post(jobs, { headers: unsigned, data: input })).status()).toBe(403)
  expect((await page.request.post(jobs, {
    headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() }, data: { ...input, provider: 'gpu' },
  })).status()).toBe(422)
  expect(await (await page.request.get(jobs, { headers })).json()).toEqual([])
  const [initial] = await Promise.all([
    responseFor(page, 'POST', jobs),
    generate.evaluate((element) => { element.form.requestSubmit(); element.form.requestSubmit() }),
  ])
  expect(initial.status()).toBe(202)
  const data = initial.request().postDataJSON()
  expect(data).toEqual(input)
  const key = await initial.request().headerValue('idempotency-key')
  const replay = await page.request.post(jobs, { headers: { ...headers, 'Idempotency-Key': key }, data })
  expect(replay.status()).toBe(202)
  expect((await replay.json()).id).toBe((await initial.json()).id)
  const row = page.locator('.creative li').filter({ hasText: 'Simulated AI image' })
  await expect(row).toContainText('The simulation failed. No draft was saved.', { timeout: 35_000 })
  expect(await (await page.request.get(campaign + '/creative-variants', { headers })).json()).toEqual([])
  const [retry] = await Promise.all([
    responseFor(page, 'POST', /\/creative-jobs\/[^/]+\/retry$/), button(row, 'Retry').click(),
  ])
  expect(retry.status()).toBe(202)
  const card = page.locator('.creative__variant')
  await expect(card).toContainText('Draft', { timeout: 35_000 })
  await expect(card).toContainText('Simulated AI image')
  await expect(card).toContainText('en / 1:1')
  const image = card.getByRole('img')
  await expect.poll(() => image.evaluate((img) => img.naturalWidth)).toBeGreaterThan(0)
  const media = await image.getAttribute('src')
  expect(media).toMatch(/^\/api\/v1\/businesses\/[^/]+\/creative-assets\/[^/]+\/media$/)
  const png = await page.request.get(media)
  expect(png.status()).toBe(200)
  expect(png.headers()).toMatchObject({
    'content-type': 'image/png', 'cache-control': 'no-store', 'x-content-type-options': 'nosniff',
    'cross-origin-resource-policy': 'same-origin',
  })
  expect((await request.get(media)).status()).toBe(401)
  return { media, data }
}

test('owner keeps an approved version while requesting, rendering and comparing a revision', { tag: ['@image-demo', '@cpu-container'] }, async ({ page, request }) => {
  await signIn(page, 'creative-owner')
  await selectBusiness(page)
  await createCampaign(page, 'Synthetic creative revision history')
  const campaign = campaignPath(page)
  const headers = await tenantHeaders(page)
  const container = process.env.MARKETPILOT_E2E_CONTAINER === '1'
  const work = () => request.post('/__e2e/creative/step', { headers: { 'X-MarketPilot-E2E': token } })
  let proof
  if (container) {
    proof = await retryContainerDraft(page, request, campaign, headers)
  } else {
    const plan = await page.request.post(campaign + '/creative-plans', { headers, data: { theme: 'blue' } })
    expect(plan.status()).toBe(201)
    const original = await page.request.post(campaign + '/creative-jobs', {
      headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
      data: { plan_id: (await plan.json()).id, locale: 'en', ratio: '1:1' },
    })
    expect(original.status()).toBe(202)
    expect(await (await work()).json()).toMatchObject({ processed: true })
    await button(page, 'Creative').click()
  }
  const card = page.locator('.creative__variant').first()
  await expect(card.getByRole('img')).toBeVisible()
  const manual = container && !process.env.CI && process.env.MARKETPILOT_E2E_IMAGE_WALKTHROUGH === '1'
  const approve = button(card, 'Approve')
  const reviewPath = /\/creative-variants\/[^/]+\/review$/
  if (manual) {
    await approve.focus()
    console.log('Review the simulated English draft in Chrome. Click Approve within 90 seconds to continue.')
  }
  const [approval] = await Promise.all([
    page.waitForResponse((response) => response.request().method() === 'PATCH' && reviewPath.test(new URL(response.url()).pathname),
      { timeout: manual ? 90_000 : 15_000 }),
    manual ? undefined : approve.click(),
  ])
  expect(approval.status()).toBe(200)
  expect(await approval.json()).toMatchObject({ review_status: 'approved' })
  await card.getByRole('button', { name: 'Inspect version' }).click()
  const inspector = page.getByRole('region', { name: 'Inspect version' })
  await expect(inspector.getByRole('heading', { name: 'Review history' })).toBeVisible()
  await expect(inspector.getByText('You', { exact: true })).toBeVisible()
  await inspector.getByRole('button', { name: 'Request changes' }).click()
  const reason = 'اعرض Cairo 24 في تصميم أعرض.'
  await inspector.getByLabel('Reason for requesting changes').fill(reason)
  const [requested] = await Promise.all([
    responseFor(page, 'PATCH', /\/creative-variants\/[^/]+\/review$/), button(page, 'Save revision request').click(),
  ])
  expect(requested.status()).toBe(200)
  expect(await requested.json()).toMatchObject({ review_status: 'approved', review_version: 2 })
  await expect(inspector.getByText(reason, { exact: true })).toHaveAttribute('dir', 'auto')
  await button(page, 'Prepare revision').click()
  await expect(page.getByLabel('Plan revision')).toBeFocused()
  await page.getByLabel('Aspect ratio').selectOption('16:9')
  if (container) {
    await page.getByLabel('Language', { exact: true }).selectOption('ar-EG')
    await button(page, 'ع').click()
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  }
  const [revision] = await Promise.all([
    responseFor(page, 'POST', campaign + '/creative-jobs'),
    button(page, container ? 'إنشاء صورة بالذكاء الاصطناعي' : 'Generate AI Image').click(),
  ])
  expect(revision.status()).toBe(202)
  expect(revision.request().postDataJSON().revision_request_id).toMatch(/^[0-9a-f-]{36}$/)
  if (!container) expect(await (await work()).json()).toMatchObject({ processed: true })
  await expect(page.locator('.creative__variant')).toHaveCount(2, { timeout: container ? 35_000 : 12_000 })
  if (container) {
    await expect(card).toContainText('صورة بمحاكاة الذكاء الاصطناعي')
    await expect(card).toContainText('ar-EG / 16:9')
    await button(page, 'EN').click()
  }
  const variants = await (await page.request.get(campaign + '/creative-variants', { headers })).json()
  const [revised, initial] = variants
  expect(revised).toMatchObject({ review_status: 'draft', source_variant_id: initial.id })
  expect(initial.review_status).toBe('approved')
  const compare = page.getByRole('region', { name: 'Compare versions' })
  await compare.getByRole('combobox', { name: 'Version A', exact: true }).selectOption(initial.id)
  await compare.getByRole('combobox', { name: 'Version B', exact: true }).selectOption(revised.id)
  await expect(compare.getByRole('img', { name: 'Version A' })).toBeVisible()
  await expect(compare.getByRole('img', { name: 'Version B' })).toBeVisible()
  await expect(compare.getByText('Simulated AI image', { exact: true })).toHaveCount(2)
  await expect(compare.getByText('Rendered files differ')).toBeVisible()
  await expect(compare.getByRole('combobox', { name: 'Version A', exact: true }).locator('option:checked')).toHaveText(/Plan revision 1/)
  await expect(compare).not.toContainText('NaN')
  if (container) {
    const path = new URL(page.url()).pathname
    await signOut(page)
    await signIn(page, 'viewer')
    await page.goto(path)
    await button(page, 'Creative').click()
    await expect(card).toContainText('Draft')
    await expect(button(page, 'Approve')).toHaveCount(0)
    const viewer = await tenantHeaders(page)
    const denied = await page.request.patch(campaign + '/creative-variants/' + revised.id + '/review', {
      headers: viewer, data: { decision: 'approved', expected_version: revised.review_version },
    })
    expect(denied.status()).toBe(403)
    expect((await page.request.post(campaign + '/creative-jobs', {
      headers: { ...viewer, 'Idempotency-Key': crypto.randomUUID() }, data: proof.data,
    })).status()).toBe(403)
    await signOut(page)
    await signIn(page, 'other')
    expect((await page.request.get(proof.media)).status()).toBe(404)
    return
  }
  await useLegacyCreativeList(page)
  await expect(page.locator('.creative__variant').getByRole('img')).toHaveCount(2)
  await expect(page.locator('.creative__variant').getByText(/^Approved\s*·/)).toHaveCount(1)
  await expect(page.getByRole('region', { name: 'Compare versions' })).toHaveCount(0)
  await page.route(/\/creative-jobs$/, (route) => route.request().method() === 'POST'
    ? route.fulfill({ status: 429, json: { detail: 'Daily creative quota reached' } }) : route.fallback())
  await button(page, 'Generate AI Image').click()
  await expect(page.getByRole('alert')).toHaveText('The creative quota or storage limit has been reached.')
})

test('marketing CRUD, bilingual generation, review and history persist across reload', async ({ page }) => {
  await signIn(page)
  await page.getByLabel('Business display name').fill('Browser-created bakery')
  const [business] = await Promise.all([
    responseFor(page, 'POST', '/api/v1/businesses'),
    button(page, 'Create business').click(),
  ])
  expect(business.status()).toBe(201)
  expect(await business.json()).toMatchObject({ display_name: 'Browser-created bakery', role: 'owner' })
  await selectBusiness(page, 'Browser-created bakery')
  const title = 'Pastry weekend browser campaign'
  await createCampaign(page, title)
  await expect(page.getByText('1200.50 EGP', { exact: true })).toBeVisible()
  await page.goto('/campaigns')
  const campaignRow = page.getByRole('row').filter({ hasText: title })
  await expect(campaignRow).toContainText('Cairo Bakery')
  await campaignRow.getByRole('link', { name: 'Open' }).click()

  await button(page, 'Edit campaign details').click()
  await page.getByLabel('Business name').fill('Cairo Weekend Bakery')
  await page.getByLabel('Budget amount (optional)').clear()
  const [updated] = await Promise.all([
    responseFor(page, 'PATCH', campaignPath(page)),
    page.locator('form.campaign-form').getByRole('button', { name: 'Save changes' }).click(),
  ])
  expect(updated.status()).toBe(200)
  expect(updated.request().postDataJSON()).toEqual({ business_name: 'Cairo Weekend Bakery', budget: null })
  expect(await updated.json()).toMatchObject({ business_name: 'Cairo Weekend Bakery', budget: null })
  await expect(page.getByText('1200.50 EGP', { exact: true })).toHaveCount(0)

  const audience = override(page)
  await expect(audience).toHaveAccessibleDescription('Leave blank to use the campaign’s saved target audience.')
  await expect(page.getByText(/live AI provider may charge/)).toBeVisible()
  await audience.focus()
  const first = await generate(page, () => audience.press('Enter'), {})
  expect(first.contents.map((row) => row.language).sort()).toEqual(['arabic', 'english'])
  for (const row of first.contents) {
    expect(row).toMatchObject({
      provider: 'fake',
      review_status: 'draft',
      source_references: [],
      input_snapshot: { audience: 'Local families', tone: 'informative' },
    })
  }
  await expect(packages(page)).toHaveCount(2)
  const english = page.locator('.pkg[dir="ltr"]')
  const arabic = page.locator('.pkg[dir="rtl"]')
  await expect(english.locator('.pkg__field')).toHaveCount(5)
  await expect(arabic.locator('.pkg__field')).toHaveCount(5)
  const edited = 'Edited weekend pastry headline'
  await button(english, 'Edit').click()
  await english.getByRole('textbox').first().fill(edited)
  await button(english, 'Save changes').click()
  await expect(english.getByText(edited, { exact: true })).toBeVisible()
  await button(english, 'Approve').click()
  await expect(english.getByText('Approved', { exact: true })).toBeVisible()
  await expect(arabic.getByText('Draft', { exact: true })).toBeVisible()

  await audience.fill('  Office workers  ')
  const second = await generate(page, () => button(page, 'Generate draft').click(), { audience: 'Office workers' })
  expect(second.contents[0].input_snapshot).toMatchObject({
    audience: 'Office workers', target_audience: 'Local families',
  })
  expect(second.contents[0].generation_id).not.toBe(first.contents[0].generation_id)
  await page.reload()
  await expect(page.getByText('Cairo Weekend Bakery', { exact: true })).toBeVisible()
  await expect(page.getByText('1200.50 EGP', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Generation history' })).toBeVisible()
  await expect(packages(page)).toHaveCount(4)
  const reviewedHistory = english.filter({ hasText: edited })
  await expect(reviewedHistory.getByText('Approved', { exact: true })).toBeVisible()
  await expect(button(reviewedHistory, 'Edit')).toHaveCount(0)
  await signOut(page)
  expect((await page.request.get('/api/v1/auth/me')).status()).toBe(401)
  await page.goBack()
  await expect(page).toHaveURL(/\/login$/)
  await expect(page.getByText(edited, { exact: true })).toHaveCount(0)
})

test('legacy generation keeps its required audience, tone and traffic sources', async ({ page }) => {
  await signIn(page)
  await selectBusiness(page)
  await createCampaign(page, 'Seat belt browser campaign', false)
  const audience = page.getByLabel('Audience', { exact: true })
  const tone = page.getByLabel('Tone', { exact: true })
  await expect(button(page, 'Generate text')).toBeDisabled()
  await expect(tone).toHaveValue('informative')
  await audience.fill('Drivers in Egypt')
  await tone.selectOption('formal')
  const saved = await generate(page, () => button(page, 'Generate text').click(), {
    audience: 'Drivers in Egypt', tone: 'formal',
  })
  expect(saved.contents[0]).toMatchObject({
    provider: 'fake', prompt_version: 'traffic-text-v2-sourced',
    source_references: expect.arrayContaining([expect.objectContaining({ id: 'who-seat-belts' })]),
  })

  const legacy = await page.request.post(campaignsPath, {
    headers: await tenantHeaders(page),
    data: { domain: 'marketing', title: 'Historical domain browser campaign', objective: 'Legacy rows' },
  })
  expect(legacy.status()).toBe(201)
  const record = await legacy.json()
  expect(record).not.toHaveProperty('campaign_type')
  await page.goto('/campaigns/' + record.id)
  await expect(button(page, 'Generate text')).toBeDisabled()
  await expect(tone).toHaveValue('informative')
  await expect(override(page)).toHaveCount(0)
})

test('marketing failures stay safe and Arabic RTL labels remain accessible', async ({ page, request }) => {
  await signIn(page)
  await selectBusiness(page)
  await createCampaign(page, 'Safe errors browser campaign')
  await generate(page, () => button(page, 'Generate draft').click(), {})
  const before = await savedHistory(page)
  expect(before).toHaveLength(2)
  const callCount = (await testStatus(request)).provider_calls
  const pastedCredential = 'Authorization: Bearer integration-fake-bearer-0123456789'
  await override(page).fill(pastedCredential)
  const blocked = await generate(page, () => button(page, 'Generate draft').click(), {
    audience: pastedCredential,
  }, 422)
  expect(JSON.stringify(blocked)).not.toContain(pastedCredential)
  await expect(page.getByRole('alert')).toContainText('Remove any pasted API keys')
  await expect(page.getByRole('alert')).not.toContainText('integration-fake-bearer')
  expect((await testStatus(request)).provider_calls).toBe(callCount)
  expect(await savedHistory(page)).toEqual(before)

  await override(page).fill('E2E unsupported claim')
  await generate(page, () => button(page, 'Generate draft').click(), { audience: 'E2E unsupported claim' }, 502)
  await expect(page.getByRole('alert')).toContainText('The generated draft could not be accepted')
  await expect(page.getByRole('alert')).not.toContainText('Save 75%')
  expect(await savedHistory(page)).toEqual(before)

  await override(page).fill('E2E provider failure')
  await generate(page, () => button(page, 'Generate draft').click(), { audience: 'E2E provider failure' }, 503)
  await expect(page.getByRole('alert')).toContainText('The generation service is unavailable')
  await expect(page.getByRole('alert')).not.toContainText('E2E_INTERNAL_PROVIDER_DETAIL')
  expect(await savedHistory(page)).toEqual(before)

  await button(page, 'ع').click()
  await expect(page.locator('html')).toHaveAttribute('lang', 'ar')
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  const arabicAudience = page.getByLabel('جمهور بديل (اختياري)')
  await expect(arabicAudience).toHaveAccessibleDescription('اترك الحقل فارغًا لاستخدام الجمهور المستهدف المحفوظ في الحملة.')
  await expect(page.getByRole('alert')).toContainText('خدمة التوليد غير متاحة')
  await arabicAudience.focus()
  await page.keyboard.press('Tab')
  await expect(button(page, 'توليد مسودة')).toBeFocused()
})

test('same-turn submissions send one POST and refresh past an older delayed GET', async ({ page }) => {
  await signIn(page)
  await selectBusiness(page)
  await createCampaign(page, 'Delayed generations browser campaign')
  const path = campaignPath(page)
  const staleReady = Promise.withResolvers()
  const postReady = Promise.withResolvers()
  const releaseStale = Promise.withResolvers()
  const releasePost = Promise.withResolvers()
  let staleRequest
  let aborted = false
  let reads = 0
  let posts = 0
  page.on('requestfailed', (request) => { if (request === staleRequest) aborted = true })
  await page.route((url) => url.pathname === path + '/contents', async (route) => {
    if (++reads !== 1) {
      await route.continue()
      return
    }
    staleRequest = route.request()
    const response = await route.fetch({ maxRedirects: 0 })
    staleReady.resolve(await response.json())
    await releaseStale.promise
    if (!aborted) await route.fulfill({ response }).catch(() => {})
  })
  await page.route((url) => url.pathname === path + '/generate-text', async (route) => {
    posts++
    expect(route.request().postDataJSON()).toEqual({})
    const response = await route.fetch({ maxRedirects: 0 })
    postReady.resolve(response.status())
    await releasePost.promise
    await route.fulfill({ response })
  })

  try {
    await page.reload()
    expect(await staleReady.promise).toEqual([])
    await override(page).fill('   ')
    expect(posts).toBe(0)
    await page.locator('form').filter({ has: button(page, 'Generate draft') }).evaluate((form) => {
      form.requestSubmit()
      form.requestSubmit()
    })
    expect(await postReady.promise).toBe(201)
    await expect(button(page, 'Generate draft')).toBeDisabled()
    releasePost.resolve()
    await expect(packages(page)).toHaveCount(2)
    await expect.poll(() => aborted).toBe(true)
    expect(reads).toBeGreaterThanOrEqual(2)
    releaseStale.resolve()
    await expect(packages(page)).toHaveCount(2)
    expect(posts).toBe(1)
    expect(await savedHistory(page)).toHaveLength(2)
  } finally {
    releaseStale.resolve()
    releasePost.resolve()
  }
})

test('switching businesses discards delayed reads and account switching keeps private data separate', async ({ page }) => {
  await signIn(page)
  await selectBusiness(page)
  const title = 'Shared business secret campaign'
  await createCampaign(page, title)
  const id = campaignPath(page)
  const oldBusiness = (await tenantHeaders(page))['X-Business-ID']
  const started = Promise.withResolvers()
  const release = Promise.withResolvers()
  await page.route(
    (url) => url.pathname === campaignsPath,
    async (route) => {
      if (route.request().headers()['x-business-id'] !== oldBusiness) return route.continue()
      const response = await route.fetch({ maxRedirects: 0 })
      started.resolve((await response.json()).some((row) => row.title === title))
      await release.promise
      await route.fulfill({ response }).catch(() => {})
    },
  )
  try {
    await page.getByRole('link', { name: 'Campaigns', exact: true }).click()
    expect(await started.promise).toBe(true)
    await selectBusiness(page, 'Alternate Studio')
    await expect(page.getByText(title, { exact: true })).toHaveCount(0)
    release.resolve()
    await expect(page.getByText('No campaigns yet.', { exact: true })).toBeVisible()
    await expect(page.getByText(title, { exact: true })).toHaveCount(0)
    expect((await page.request.get(id, { headers: await tenantHeaders(page) })).status()).toBe(404)
    await page.reload()
    await expect(page.getByLabel('Business', { exact: true }).locator('option:checked')).toHaveText('Alternate Studio · Owner')
    await signOut(page)
    await signIn(page, 'other')
    await selectBusiness(page, 'Private Workshop')
    await expect(page.getByText(title, { exact: true })).toHaveCount(0)
    await expect(page.getByText('Quarantined browser fixture', { exact: true })).toHaveCount(0)
    await expect(page.getByLabel('Business', { exact: true }).locator('option')).toHaveCount(2)
  } finally {
    release.resolve()
  }
})

test('viewers cannot write, editors can edit to draft, and owner review remains explicit', async ({ page }) => {
  await signIn(page)
  await selectBusiness(page)
  await createCampaign(page, 'Role permission browser campaign')
  const path = new URL(page.url()).pathname
  await generate(page, () => button(page, 'Generate draft').click(), {})
  const english = page.locator('.pkg[dir="ltr"]')
  await button(english, 'Approve').click()
  await expect(english.getByText('Approved', { exact: true })).toBeVisible()
  await signOut(page)

  await signIn(page, 'viewer')
  await page.goto(path)
  await expect(english.getByText('Approved', { exact: true })).toBeVisible()
  for (const action of ['Generate draft', 'Edit campaign details', 'Delete campaign', 'Edit', 'Approve', 'Reject']) {
    await expect(button(page, action)).toHaveCount(0)
  }
  await page.goto('/campaigns/new')
  await expect(page.getByRole('alert')).toContainText('permission')
  await signOut(page)

  await signIn(page, 'editor')
  await page.goto(path)
  await expect(button(page, 'Generate draft')).toBeVisible()
  await expect(button(page, 'Edit campaign details')).toBeVisible()
  await expect(button(page, 'Delete campaign')).toHaveCount(0)
  await expect(button(english, 'Approve')).toHaveCount(0)
  await expect(button(english, 'Reject')).toHaveCount(0)
  await button(english, 'Edit').click()
  await english.getByRole('textbox').first().fill('Updated by the editor')
  await button(english, 'Save changes').click()
  await expect(english.getByText('Draft', { exact: true })).toBeVisible()
  await expect(english.getByText('Updated by the editor')).toBeVisible()
})

async function fakeLink(request, email, purpose) {
  let message
  await expect.poll(async () => {
    const response = await request.get('/__e2e/mail', {
      params: { email }, headers: { 'X-MarketPilot-E2E': token },
    })
    message = (await response.json()).find((item) => item.purpose === purpose)
    return Boolean(message)
  }).toBe(true)
  return new URLSearchParams({ email: message.email, token: message.token })
}

test('verification and recovery use fake email, consume URL fragments, and revoke sessions', async ({ page, request }) => {
  await page.goto('/login')
  await expect(page.getByRole('link', { name: 'Request pilot access' })).toHaveCount(0)
  await page.goto('/register')
  await expect(page.getByRole('heading', { name: 'Pilot registration is closed' })).toBeVisible()
  await page.goto('/request-verification')
  await page.getByLabel('Email address').fill(address('verify'))
  await button(page, 'Send email link').click()
  await expect(page.getByRole('status')).toHaveText('If the address is eligible, it will receive account instructions.')
  const verificationLink = '/verify-email#' + await fakeLink(request, address('verify'), 'verify_email')
  await page.goto(verificationLink)
  await expect(page).toHaveURL(/\/verify-email$/)
  const proof = new URLSearchParams(verificationLink.split('#')[1]).get('token')
  expect(await page.evaluate((value) => [document.body.innerText, JSON.stringify(localStorage),
    JSON.stringify(sessionStorage)].some((part) => part.includes(value)), proof)).toBe(false)
  const password = 'different synthetic browser passphrase'
  await page.getByLabel('New password').fill(password)
  await button(page, 'Save password').click()
  await expect(page.getByRole('status')).toContainText('Email verified')
  await page.goto(verificationLink)
  await page.getByLabel('New password').fill(password)
  await button(page, 'Save password').click()
  await expect(page.getByRole('alert')).toHaveText('This link is invalid, expired, or already used.')
  await signIn(page, 'verify', password)
  await signOut(page)

  await signIn(page, 'recover')
  await page.goto('/forgot-password')
  await page.getByLabel('Email address').fill(address('recover'))
  await button(page, 'Send email link').click()
  await expect(page.getByRole('status')).toContainText('If the address is eligible')
  await page.goto('/reset-password#' + await fakeLink(request, address('recover'), 'reset_password'))
  await expect(page).toHaveURL(/\/reset-password$/)
  await page.getByLabel('New password').fill(password)
  await button(page, 'Save password').click()
  await expect(page.getByRole('status')).toContainText('Password updated')
  expect((await page.request.get('/api/v1/auth/me')).status()).toBe(401)
  await signIn(page, 'recover', password)
})

test('an expired session clears campaign views and asks for a fresh login', async ({ page }) => {
  await signIn(page)
  await selectBusiness(page)
  await createCampaign(page, 'Session invalidation campaign')
  const response = await page.request.post('/api/v1/auth/logout', { headers: await tenantHeaders(page) })
  expect(response.status()).toBe(204)
  await page.getByRole('link', { name: 'Campaigns', exact: true }).click()
  await expect(page).toHaveURL(/\/login$/)
  await expect(page.getByText('Your session ended. Sign in to continue.')).toBeVisible()
  await expect(page.getByText('Session invalidation campaign')).toHaveCount(0)
})

async function openExpiringCampaign(page, mode, title) {
  await signIn(page, 'expiry-owner')
  await selectBusiness(page)
  await createCampaign(page, title)
  const result = await page.request.post('/__e2e/session-deadline', {
    headers: { 'X-MarketPilot-E2E': token }, data: { mode },
  })
  expect(result.status()).toBe(200)
  const { expires_at: deadline } = await result.json()
  await page.reload()
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  return Date.parse(deadline)
}

for (const mode of ['idle', 'absolute']) {
  test(`the open workspace clears at its declared ${mode} deadline without an API request`, async ({ page }) => {
    const title = `Private ${mode} deadline campaign`
    const deadline = await openExpiringCampaign(page, mode, title)
    expect(Date.now()).toBeLessThan(deadline)
    const requests = []
    page.on('request', (request) => {
      const { pathname } = new URL(request.url())
      if (pathname.startsWith('/api/v1/') && pathname !== '/api/v1/auth/capabilities') requests.push(pathname)
    })
    await expect(page).toHaveURL(/\/login$/, { timeout: 8000 })
    await expect(page.getByText('Your session ended. Sign in to continue.')).toBeVisible()
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    await expect(page.getByLabel('Business', { exact: true })).toHaveCount(0)
    expect(requests).toEqual([])
    await expect.poll(() => Date.now()).toBeGreaterThan(deadline + 50)
    expect((await page.request.get('/api/v1/auth/me?renew_idle=false')).status()).toBe(401)
  })
}

async function setTabVisibility(page, hidden) {
  await page.evaluate((isHidden) => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: isHidden })
    document.dispatchEvent(new Event('visibilitychange'))
  }, hidden)
}

test('a frozen tab hides private data during its expired-session check', async ({ page, context }) => {
  const title = 'Private content before tab suspension'
  const deadline = await openExpiringCampaign(page, 'idle', title)
  const cd = await context.newCDPSession(page)
  const started = Promise.withResolvers()
  const release = Promise.withResolvers()
  await page.route((url) => url.pathname === '/api/v1/auth/me', async (route) => {
    const response = await route.fetch({ maxRedirects: 0 })
    started.resolve({ status: response.status(), renew: new URL(route.request().url()).searchParams.get('renew_idle') })
    await release.promise
    await route.fulfill({ response }).catch(() => {})
  })

  try {
    await setTabVisibility(page, true)
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    await cd.send('Page.setWebLifecycleState', { state: 'frozen' })
    await expect.poll(() => Date.now(), { timeout: 8000 }).toBeGreaterThan(deadline + 50)
    await cd.send('Page.setWebLifecycleState', { state: 'active' })
    await setTabVisibility(page, false)
    expect(await started.promise).toEqual({ status: 401, renew: 'false' })
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    await expect(page.getByLabel('Business', { exact: true })).toHaveCount(0)
    await expect(page).toHaveURL(/\/campaigns\/\d+$/)
    release.resolve()
    await expect(page).toHaveURL(/\/login$/)
  } finally {
    release.resolve()
    await cd.send('Page.setWebLifecycleState', { state: 'active' }).catch(() => {})
  }
})

test('browser Back restores a shielded document from BFCache after expiry', async ({ page }) => {
  const title = 'Cached browser Back campaign'
  const deadline = await openExpiringCampaign(page, 'absolute', title)
  const started = Promise.withResolvers()
  const release = Promise.withResolvers()
  await page.evaluate((privateTitle) => {
    function containsPrivateTitle() {
      return Array.from(document.querySelectorAll('h1')).some((heading) => heading.textContent === privateTitle)
    }
    window.addEventListener('pagehide', () => { window.privateAtHide = containsPrivateTitle() })
    window.addEventListener('pageshow', (event) => {
      window.restoreEvidence = { fromCache: event.persisted, privateAtHide: window.privateAtHide, privateAtShow: containsPrivateTitle() }
    })
  }, title)

  try {
    await page.goto('/health')
    await expect.poll(() => Date.now(), { timeout: 8000 }).toBeGreaterThan(deadline + 50)
    await page.route((url) => url.pathname === '/api/v1/auth/me', async (route) => {
      const response = await route.fetch({ maxRedirects: 0 })
      started.resolve(response.status())
      await release.promise
      await route.fulfill({ response }).catch(() => {})
    })
    await page.goBack({ waitUntil: 'commit' })
    expect(await started.promise).toBe(401)
    expect(await page.evaluate(() => window.restoreEvidence)).toEqual({
      fromCache: true, privateAtHide: false, privateAtShow: false,
    })
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    release.resolve()
    await expect(page).toHaveURL(/\/login$/)
  } finally {
    release.resolve()
  }
})

test('focus does not renew idle expiry and overlapping resume events share one passive check', async ({ page }) => {
  await signIn(page, 'expiry-owner')
  await selectBusiness(page)
  const title = 'Valid session on resume'
  await createCampaign(page, title)
  const initial = await (await page.request.get('/api/v1/auth/me?renew_idle=false')).json()
  const checks = []
  const started = Promise.withResolvers()
  const release = Promise.withResolvers()
  await page.route((url) => url.pathname === '/api/v1/auth/me', async (route) => {
    checks.push(new URL(route.request().url()).search)
    const response = await route.fetch({ maxRedirects: 0 })
    started.resolve(await response.json())
    await release.promise
    await route.fulfill({ response }).catch(() => {})
  })
  try {
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(page.getByRole('heading', { name: title })).toBeVisible()
    await setTabVisibility(page, true)
    await setTabVisibility(page, false)
    const resumed = await started.promise
    await page.evaluate(() => {
      window.dispatchEvent(new Event('focus'))
      window.dispatchEvent(new PageTransitionEvent('pageshow'))
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    expect(checks).toEqual(['?renew_idle=false'])
    expect(resumed.idle_expires_at).toBe(initial.idle_expires_at)
    expect(resumed.absolute_expires_at).toBe(initial.absolute_expires_at)
    release.resolve()
    await expect(page.getByRole('heading', { name: title })).toBeVisible()
  } finally {
    release.resolve()
  }
})

test('a stale CSRF proof triggers session restore without replaying the mutation', async ({ page }) => {
  await signIn(page)
  const replacement = await page.request.post('/api/v1/auth/login', {
    headers: { Origin: new URL(page.url()).origin, 'X-MarketPilot-Login': '1' },
    data: { email: address('other'), password: browserPassword },
  })
  expect(replacement.status()).toBe(200)
  let writes = 0
  page.on('request', (request) => {
    if (new URL(request.url()).pathname === '/api/v1/businesses' && request.method() === 'POST') writes++
  })
  await page.getByLabel('Business display name').fill('Never created')
  const [denied] = await Promise.all([
    responseFor(page, 'POST', '/api/v1/businesses'),
    button(page, 'Create business').click(),
  ])
  expect(denied.status()).toBe(403)
  await expect(page.getByLabel('Business', { exact: true }).locator('option:checked')).toHaveText('Private Workshop · Owner')
  await expect(page.getByText('Never created')).toHaveCount(0)
  expect(writes).toBe(1)
  await page.getByLabel('Business display name').fill('Created after CSRF restore')
  const [accepted] = await Promise.all([
    responseFor(page, 'POST', '/api/v1/businesses'),
    button(page, 'Create business').click(),
  ])
  expect(accepted.status()).toBe(201)
})

test('authentication shows server retry timing and safe temporary failure messages', async ({ page }) => {
  const loginPath = '/api/v1/auth/login'
  await page.goto('/login')
  await page.getByLabel('Email address').fill(address('limits'))
  await page.getByLabel('Password', { exact: true }).fill('synthetic incorrect passphrase')
  for (let i = 0; i < 9; i++) {
    const [response] = await Promise.all([responseFor(page, 'POST', loginPath), button(page, 'Sign in').click()])
    expect(response.status()).toBe(i === 8 ? 429 : 401)
    if (i < 8) await expect(page.getByRole('alert')).toHaveText('The email address or password is incorrect.')
    else {
      const retry = await response.headerValue('retry-after')
      expect(Number(retry)).toBeGreaterThan(0)
      await expect(page.getByRole('alert')).toHaveText(`Too many attempts. Try again in ${retry} seconds.`)
    }
  }
  // Only this auxiliary UI error is stubbed. Account and generation flows use the real API.
  await page.route((url) => url.pathname === loginPath, (route) =>
    route.fulfill({ status: 503, json: { detail: 'PRIVATE_TEST_DETAIL' } }))
  await button(page, 'Sign in').click()
  await expect(page.getByRole('alert')).toHaveText('This service is temporarily unavailable. Try again later.')
})

test('cross-tab logout hides cached campaigns before a held session response returns', async ({ page, context }) => {
  await signIn(page, 'tab-owner')
  await selectBusiness(page)
  const title = 'Private campaign in the first tab'
  await createCampaign(page, title)
  const saved = await generate(page, () => button(page, 'Generate draft').click(), {})
  const privateDraft = saved.contents.find((item) => item.language === 'english').content.headline
  const detail = new URL(page.url()).pathname
  const scopedPath = campaignPath(page)
  const second = await context.newPage()
  await second.goto('/businesses')
  await expect(second.getByRole('heading', { name: 'Businesses' })).toBeVisible()

  const meStarted = Promise.withResolvers()
  const releaseMe = Promise.withResolvers()
  const contentsStarted = Promise.withResolvers()
  const releaseContents = Promise.withResolvers()
  const attemptedMeDelivery = Promise.withResolvers()
  let holdingMe = false
  await page.route((url) => url.pathname === scopedPath + '/contents', async (route) => {
    const response = await route.fetch({ maxRedirects: 0 })
    contentsStarted.resolve(await response.json())
    await releaseContents.promise
    await route.fulfill({ response }).catch(() => {})
  })
  await page.reload()
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  expect((await contentsStarted.promise).some((item) => item.content.headline === privateDraft)).toBe(true)
  await page.route((url) => url.pathname === '/api/v1/auth/me', async (route) => {
    const response = await route.fetch({ maxRedirects: 0 })
    if (holdingMe) return route.fulfill({ response })
    holdingMe = true
    meStarted.resolve(response.status())
    await releaseMe.promise
    await route.fulfill({ response }).catch(() => {})
    attemptedMeDelivery.resolve()
  })

  try {
    await page.evaluate(() => {
      window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }))
      window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
    })
    expect(await meStarted.promise).toBe(200)
    await signOut(second)
    expect((await second.request.get('/api/v1/auth/me')).status()).toBe(401)
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)

    await signIn(second, 'tab-replacement')
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    releaseMe.resolve()
    releaseContents.resolve()
    await attemptedMeDelivery.promise
    await page.getByRole('link', { name: 'Businesses', exact: true }).click()
    await expect(page.getByLabel('Business', { exact: true }).locator('option:checked')).toHaveText('Private Workshop · Owner')
    await page.goto(detail)
    await expect(page.getByRole('alert')).toHaveText('This campaign could not be found.')
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    await expect(page.getByText(privateDraft, { exact: true })).toHaveCount(0)
  } finally {
    releaseContents.resolve()
    releaseMe.resolve()
  }
})

test('membership denial hides the tenant while fresh memberships are still pending', async ({ page, request }) => {
  await signIn(page, 'revoked-owner')
  await selectBusiness(page)
  await page.goto('/campaigns/999999')
  await expect(page.getByRole('alert')).toHaveText('This campaign could not be found.')
  await expect(page.getByLabel('Business', { exact: true }).locator('option:checked')).toHaveText('Shared Bakery · Owner')

  const title = 'Campaign in the revoked business'
  await createCampaign(page, title)
  const revoked = await page.request.post('/__e2e/revoke-membership', {
    headers: { 'X-MarketPilot-E2E': token },
    data: { business_id: (await tenantHeaders(page))['X-Business-ID'] },
  })
  expect(revoked.status()).toBe(200)
  const providerCalls = (await testStatus(request)).provider_calls
  const started = Promise.withResolvers()
  const release = Promise.withResolvers()
  await page.route((url) => url.pathname === '/api/v1/businesses', async (route) => {
    const response = await route.fetch({ maxRedirects: 0 })
    started.resolve((await response.json()).map((business) => business.display_name))
    await release.promise
    await route.fulfill({ response }).catch(() => {})
  })
  try {
    const [denied] = await Promise.all([responseFor(page, 'POST', generationPath), button(page, 'Generate draft').click()])
    expect(denied.status()).toBe(404)
    expect((await testStatus(request)).provider_calls).toBe(providerCalls)
    await expect(page.getByRole('heading', { name: title })).toHaveCount(0)
    await expect(page.getByLabel('Business', { exact: true })).toHaveCount(0)
    expect(await started.promise).toEqual(['Alternate Studio'])
    expect(await denied.headerValue('x-marketpilot-error')).toBe('business_access_denied')
    release.resolve()
    await expect(page).toHaveURL(/\/businesses$/)
    await expect(page.getByRole('option', { name: 'Shared Bakery · Owner' })).toHaveCount(0)
    await selectBusiness(page, 'Alternate Studio')
    await expect(page.getByText(title, { exact: true })).toHaveCount(0)
  } finally {
    release.resolve()
  }
})

test('React Router confirmation variants scrub fragments before showing the form', async ({ page }) => {
  const proof = 's'.repeat(43)
  const urlPart = new URLSearchParams({ email: address('verify'), token: proof })
  const leakage = []
  page.on('request', (r) => {
    if ([r.url(), r.postData()].some((value) => value?.includes(proof))) leakage.push('request')
  })
  page.on('console', (message) => { if (message.text().includes(proof)) leakage.push('console') })
  for (const path of ['/verify-email', '/verify-email/', '/Verify-Email//', '/%76erify-email',
    '/reset-password', '/reset-password/', '/Reset-Password//', '/%72eset-password']) {
    await page.goto(path + '#' + urlPart)
    await expect(page.getByLabel('New password')).toBeVisible()
    expect(new URL(page.url()).hash).toBe('')
    expect(await page.evaluate((value) => [document.body.innerText, JSON.stringify(localStorage),
      JSON.stringify(sessionStorage)].some((part) => part.includes(value)), proof)).toBe(false)
  }
  await page.goto('/reset-password/#token=invalid')
  await expect(page.getByRole('alert')).toHaveText('This link is invalid, expired, or already used.')
  expect(new URL(page.url()).hash).toBe('')
  expect(leakage).toEqual([])
})

test('signed-in header fits 320px and the Arabic toggle supports pointer and keyboard input', async ({ page }) => {
  await signIn(page, 'tab-owner')
  await page.setViewportSize({ width: 320, height: 700 })
  const header = page.locator('header')
  await expect.poll(() => header.evaluate((element) => element.scrollWidth)).toBeLessThanOrEqual(320)
  await expect(button(page, 'Sign out')).toHaveCSS('color', 'rgb(255, 255, 255)')
  await button(page, 'ع').click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await button(page, 'EN').press('Enter')
  await expect(page.locator('html')).toHaveAttribute('dir', 'ltr')
})
