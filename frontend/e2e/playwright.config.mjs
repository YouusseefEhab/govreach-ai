import { defineConfig } from '@playwright/test'

const baseURL = process.env.MARKETPILOT_E2E_URL
const token = process.env.MARKETPILOT_E2E_TOKEN
if (!/^https:\/\/127\.0\.0\.1:[1-9][0-9]*$/.test(baseURL ?? '') || !/^[a-f0-9]{32}$/.test(token ?? '')) {
  throw new Error('Start the browser tests through the isolated backend pytest harness.')
}

const channel = process.env.MARKETPILOT_E2E_BROWSER ?? 'chrome'
if (!['chrome', 'msedge', 'chromium'].includes(channel)) throw new Error('Select chrome, msedge, or Playwright chromium.')
const walkthrough = !process.env.CI && process.env.MARKETPILOT_E2E_IMAGE_WALKTHROUGH === '1'
const container = process.env.MARKETPILOT_E2E_CONTAINER === '1'

export default defineConfig({
  testDir: '.',
  workers: 1,
  ...(walkthrough && { grep: /@image-demo/, timeout: 60_000 }),
  ...(container && { grep: /@cpu-container/, timeout: 150_000 }),
  reporter: 'list',
  // The isolated HTTPS listener uses a fresh self-signed certificate each run.
  use: {
    baseURL, channel, ignoreHTTPSErrors: true, serviceWorkers: 'block',
    headless: !walkthrough,
    launchOptions: { ignoreDefaultArgs: ['--disable-back-forward-cache'], slowMo: walkthrough ? 250 : 0 },
  },
})
