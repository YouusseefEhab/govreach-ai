import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { createServer } from 'vite'

let vite
let api
let links
let messages
let timing
before(async () => {
  vite = await createServer({ server: { middlewareMode: true, ws: false }, appType: 'custom' })
  api = await vite.ssrLoadModule('/src/services/api.ts')
  links = await vite.ssrLoadModule('/src/utils/accountLink.ts')
  messages = (await vite.ssrLoadModule('/src/i18n/messages.ts')).messages
  timing = await vite.ssrLoadModule('/src/utils/sessionTiming.ts')
})
after(async () => vite?.close())

test('cookie auth uses relative requests and only the headers specified by each API contract', async (t) => {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    requests.push({ ...init, path, headers: new Headers(init.headers) })
    return Response.json({})
  })
  const { publicApi, sessionApi } = api
  const session = sessionApi({ csrf: 'initial-proof', current: () => true, expired() {}, csrfRejected() {} })
  const controller = new AbortController()
  await publicApi.login('account@example.test', 'synthetic test passphrase')
  await publicApi.me()
  await publicApi.requestLink('password-reset/request', 'account@example.test')
  await publicApi.confirmLink('verification/confirm', 'account@example.test', 't'.repeat(43), 'synthetic test passphrase')
  await session.listBusinesses(controller.signal)
  await session.createBusiness('Local business')
  await session.forBusiness('business-a').listCampaigns()
  await session.forBusiness('business-b').updateContent(9, { review_status: 'approved' })
  await api.logoutSession('initial-proof')

  for (const item of requests) {
    assert.match(item.path, /^\/api\/v1\//)
    assert.equal(item.credentials, 'same-origin')
    assert.equal(item.redirect, 'error')
    assert.equal(item.cache, 'no-store')
    assert.equal(item.referrerPolicy, 'no-referrer')
    assert.equal(item.headers.has('Authorization'), false)
    assert.equal(item.headers.has('Origin'), false)
  }
  assert.equal(requests[0].headers.get('X-MarketPilot-Login'), '1')
  assert.equal(requests[1].headers.has('X-CSRF-Token'), false)
  assert.equal(requests[2].headers.get('X-MarketPilot-Account'), '1')
  assert.equal(requests[3].headers.get('X-MarketPilot-Account'), '1')
  assert.equal(requests[4].signal, controller.signal)
  assert.equal(requests[5].headers.get('X-CSRF-Token'), 'initial-proof')
  assert.equal(requests[5].headers.has('X-Business-ID'), false)
  assert.equal(requests[6].headers.get('X-Business-ID'), 'business-a')
  assert.equal(requests[6].headers.has('X-CSRF-Token'), false)
  assert.equal(requests[7].headers.get('X-Business-ID'), 'business-b')
  assert.equal(requests[7].headers.get('X-CSRF-Token'), 'initial-proof')
  assert.equal(requests[8].headers.get('X-CSRF-Token'), 'initial-proof')
  assert.equal(requests[8].headers.has('X-Business-ID'), false)
})

test('only current sessions can surface response data or invalidate the active session', async (t) => {
  let current = true
  let expires = 0
  const first = Promise.withResolvers()
  const fetch = t.mock.method(globalThis, 'fetch', () => first.promise)
  const session = api.sessionApi({
    csrf: 'test-proof', current: () => current, expired: () => expires++, csrfRejected() {},
  })
  const pending = session.forBusiness('old-business').getCampaign(7)
  current = false
  first.resolve(Response.json({ title: 'old tenant data' }))
  await assert.rejects(pending, { status: 401 })
  await assert.rejects(session.listBusinesses(), { status: 401 })
  assert.equal(fetch.mock.callCount(), 1)
  assert.equal(expires, 0)

  fetch.mock.mockImplementation(async () => Response.json({ detail: 'PRIVATE_SERVER_DETAIL' }, { status: 401 }))
  current = true
  await assert.rejects(session.listBusinesses(), { status: 401, message: 'API request failed (401)' })
  assert.equal(expires, 1)
})

test('delayed business data is discarded after the tenant view is unmounted', async (t) => {
  const reply = Promise.withResolvers()
  let mounted = true
  t.mock.method(globalThis, 'fetch', (path, init) =>
    init.headers.get('X-Business-ID') === 'new-business' ? Promise.resolve(Response.json(['new data'])) : reply.promise)
  const session = api.sessionApi({ csrf: 'test-proof', current: () => true, expired() {}, csrfRejected() {} })
  const pending = session.forBusiness('old-business', () => mounted).listCampaigns()
  mounted = false
  assert.deepEqual(await session.forBusiness('new-business').listCampaigns(), ['new data'])
  reply.resolve(Response.json(['old data']))
  await assert.rejects(pending, { status: 401 })
})

test('only an active business with the server denial discriminator is invalidated', async (t) => {
  let mounted = true
  let denied = 0
  const fetch = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ detail: 'Business not found' }, { status: 404 }))
  const session = api.sessionApi({ csrf: 'test-proof', current: () => true, expired() {}, csrfRejected() {} })
  const business = session.forBusiness('test-business', () => mounted, () => denied++)
  await assert.rejects(business.getCampaign(7), { status: 404, kind: undefined })
  assert.equal(denied, 0)

  const reply = Promise.withResolvers()
  fetch.mock.mockImplementation(() => reply.promise)
  const stale = business.getCampaign(7)
  mounted = false
  reply.resolve(Response.json({}, { status: 404, headers: { 'X-MarketPilot-Error': 'business_access_denied' } }))
  await assert.rejects(stale, { status: 404, kind: 'business-access-denied' })
  assert.equal(denied, 0)

  mounted = true
  fetch.mock.mockImplementation(async () =>
    Response.json({}, { status: 404, headers: { 'X-MarketPilot-Error': 'business_access_denied' } }))
  await assert.rejects(business.getCampaign(7), { status: 404, kind: 'business-access-denied' })
  assert.equal(denied, 1)
})

test('CSRF rotation requests revalidation without replaying a write, and errors stay redacted', async (t) => {
  let rechecked = 0
  const fetch = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ detail: 'Invalid CSRF token.' }, { status: 403 }))
  const session = api.sessionApi({
    csrf: 'older-proof', current: () => true, expired() {}, csrfRejected: () => rechecked++,
  })
  await assert.rejects(session.createBusiness('Example'), { status: 403 })
  assert.equal(rechecked, 1)
  assert.equal(fetch.mock.callCount(), 1)

  fetch.mock.mockImplementation(async () => Response.json({ detail: 'PRIVATE_MARKER' }, {
    status: 429, headers: { 'Retry-After': '23' },
  }))
  await assert.rejects(api.publicApi.requestLink('password-reset/request', 'account@example.test'), (error) => {
    assert.equal(error.retryAfter, 23)
    assert.equal(api.apiErrorKey(error), 'auth.retryAfter')
    assert.doesNotMatch(error.message, /PRIVATE_MARKER/)
    return true
  })
  assert.equal(api.apiErrorKey(new api.ApiError(503)), 'auth.unavailable')
  assert.equal(api.apiErrorKey(new TypeError()), 'auth.network')
})

test('sensitive fragments clear before use and invalid duplicates never create a confirmation', () => {
  const token = 'z'.repeat(43)
  let cleared = 0
  const clear = () => cleared++
  assert.deepEqual(links.readAccountFragment({
    pathname: '/verify-email', hash: '#email=Mixed%2Btag%40example.test&token=' + token,
  }, clear), { email: 'Mixed+tag@example.test', token })
  assert.equal(cleared, 1)
  assert.equal(links.readAccountFragment({
    pathname: '/reset-password', hash: '#email=first%40example.test&email=second%40example.test&token=' + token,
  }, clear), null)
  assert.equal(cleared, 2)
  assert.deepEqual(links.readAccountFragment({
    pathname: '/%72ESET-password//', hash: '#email=account%40example.test&token=' + token,
  }, clear), { email: 'account@example.test', token })
  assert.equal(cleared, 3)
})

test('post-login redirects stay within known app routes and security labels have Arabic translations', () => {
  for (const unsafe of ['//other.example', 'https://other.example', '/login', '/reset-password', '/campaigns/9#fragment']) {
    assert.equal(links.safeReturnPath(unsafe), '/businesses')
  }
  assert.equal(links.safeReturnPath('/campaigns/9'), '/campaigns/9')
  assert.equal(links.safeReturnPath('/campaigns/new'), '/campaigns/new')
  for (const key of Object.keys(messages.en).filter((key) => /^(auth|business)\./.test(key))) {
    assert.match(messages.ar[key], /[\u0600-\u06ff]/)
  }
})

const sessionTimes = {
  server_time: '2030-06-01T00:00:00.000000Z',
  idle_expires_at: '2030-06-01T00:00:40+00:00',
  absolute_expires_at: '2030-06-01T00:01:00Z',
}

test('the earliest server deadline caps the lease regardless of browser clock offset', () => {
  const start = { monotonic: 10, wall: Date.UTC(1998, 0, 1) }
  const idle = timing.sessionDeadline(sessionTimes, start)
  const absolute = timing.sessionDeadline({ ...sessionTimes, absolute_expires_at: '2030-06-01T00:00:20Z' }, start)
  const after = (ms) => ({ monotonic: start.monotonic + ms, wall: start.wall + ms })
  assert.equal(timing.timeRemaining(idle, after(1000)), 38999)
  assert.equal(timing.timeRemaining(absolute, after(1000)), 18999)
  assert.equal(timing.timeRemaining(idle, after(40000)), 0)
  assert.equal(timing.timeRemaining(absolute, after(20000)), 0)
})

test('invalid, missing, non-UTC and expired server deadlines fail closed', () => {
  const clock = { monotonic: 1, wall: 1 }
  for (const field of Object.keys(sessionTimes)) {
    for (const bad of [undefined, null, '', '2030-06-01T00:00:30', '2030-02-30T00:00:30Z', '2030-06-01T00:00:30+01:00']) {
      assert.equal(timing.sessionDeadline({ ...sessionTimes, [field]: bad }, clock), null)
    }
  }
  const expired = timing.sessionDeadline({ ...sessionTimes, server_time: '2030-06-01T00:01:00Z' }, clock)
  assert.equal(timing.timeRemaining(expired, clock), 0)
})

test('time spent in transit or suspended counts against the server lease', () => {
  const clock = { monotonic: 100, wall: 5000 }
  const deadline = timing.sessionDeadline(sessionTimes, clock)
  assert.equal(timing.timeRemaining(deadline, { monotonic: 1100, wall: 6000 }), 38999)
  assert.equal(timing.timeRemaining(deadline, { monotonic: 101, wall: 45000 }), 0)
  assert.equal(timing.timeRemaining(deadline, { monotonic: 101, wall: 4900 }), 0)
  assert.equal(timing.timeRemaining(deadline, { monotonic: 40100, wall: 5000 }), 0)
})

test('a cancelled timer cannot expire a replacement session and early callbacks reschedule', () => {
  const start = { monotonic: 0, wall: 0 }
  const deadline = timing.sessionDeadline(sessionTimes, start)
  let clock = start
  let expired = 0
  const scheduled = []
  const cancelled = []
  const schedule = (callback, delay) => scheduled.push({ callback, delay })
  const expire = () => expired++
  const cancelFirst = timing.scheduleDeadline(deadline, expire, () => clock, schedule, (timer) => cancelled.push(timer))
  cancelFirst()
  timing.scheduleDeadline(deadline, expire, () => clock, schedule)
  assert.deepEqual(cancelled, [1])
  scheduled[0].callback()
  assert.equal(expired, 0)
  clock = { monotonic: 39998, wall: 39998 }
  scheduled[1].callback()
  assert.equal(scheduled[2].delay, 1)
  clock = { monotonic: 39999, wall: 39999 }
  scheduled[2].callback()
  assert.equal(expired, 1)
})

test('overlapping checks coalesce and a superseded response cannot replace the current session', async () => {
  const reads = timing.createSessionReads()
  const first = reads.start()
  const delayed = Promise.withResolvers()
  const stale = delayed.promise.then(() => first.current()).finally(() => first.finish())
  assert.equal(reads.start(), null)
  const generation = reads.generation()
  reads.invalidate()
  assert.equal(first.signal.aborted, true)
  assert.notEqual(reads.generation(), generation)
  const next = reads.start()
  delayed.resolve()
  assert.equal(await stale, false)
  assert.equal(next.current(), true)
  next.finish()
  assert.equal(next.current(), false)
})

test('passive checks use the compatible auth route without requesting idle renewal', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(sessionTimes))
  const read = new AbortController()
  await api.publicApi.me(read.signal, false)
  await api.publicApi.me()
  assert.equal(fetch.mock.calls[0].arguments[0], '/api/v1/auth/me?renew_idle=false')
  assert.equal(fetch.mock.calls[0].arguments[1].signal, read.signal)
  assert.equal(fetch.mock.calls[1].arguments[0], '/api/v1/auth/me')
})
