import type { Session } from '../types/api'

type ClockReading = { monotonic: number; wall: number }
type Deadline = { started: ClockReading; duration: number }
type SessionTimes = Pick<Session, 'idle_expires_at' | 'absolute_expires_at' | 'server_time'>

const utcTimestamp = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d{1,6})?(?:Z|\+00:00)$/
const maxDelay = 2 ** 31 - 1

export function readClock(): ClockReading {
  return { monotonic: performance.now(), wall: Date.now() }
}

function parseUTC(value: unknown) {
  const match = typeof value === 'string' && utcTimestamp.exec(value)
  if (!match) return NaN
  const date = new Date(match[0])
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 19) !== match[1]) return NaN
  return date.getTime()
}

export function sessionDeadline(session: SessionTimes | null, started: ClockReading): Deadline | null {
  const duration = Math.min(parseUTC(session?.idle_expires_at), parseUTC(session?.absolute_expires_at)) -
    parseUTC(session?.server_time)
  // Measure from before the request, so its entire round trip counts against the lease.
  // Reserve one millisecond for loss of precision when parsing server timestamps.
  return Number.isFinite(duration) ? { started, duration: duration - 1 } : null
}

export function timeRemaining(deadline: Deadline, now = readClock()): number {
  const monotonic = now.monotonic - deadline.started.monotonic
  const wall = now.wall - deadline.started.wall
  // Wall elapsed time covers systems whose monotonic clock stops while asleep.
  if (!Number.isFinite(monotonic) || !Number.isFinite(wall) || monotonic < 0 || wall < 0) return 0
  return Math.max(0, deadline.duration - Math.max(monotonic, wall))
}

export function scheduleDeadline(
  deadline: Deadline, expire: () => void,
  clock = readClock, schedule = setTimeout, cancel = clearTimeout,
) {
  let cancelled = false
  let timer: ReturnType<typeof setTimeout>
  const tick = () => {
    if (cancelled) return
    const remaining = timeRemaining(deadline, clock())
    if (remaining === 0) expire()
    else timer = schedule(tick, Math.min(maxDelay, Math.ceil(remaining)))
  }
  timer = schedule(tick, Math.min(maxDelay, Math.ceil(timeRemaining(deadline, clock()))))
  return () => {
    cancelled = true
    cancel(timer)
  }
}

export function createSessionReads() {
  let generation = 0
  let active: AbortController | undefined

  function cancel() {
    const read = active
    active = undefined
    read?.abort()
  }

  return {
    generation: () => generation,
    invalidate() {
      generation++
      cancel()
    },
    cancel,
    start() {
      if (active) return null
      const read = new AbortController()
      const started = generation
      active = read
      return {
        signal: read.signal,
        current: () => active === read && generation === started,
        finish() {
          if (active === read) active = undefined
        },
      }
    },
  }
}
