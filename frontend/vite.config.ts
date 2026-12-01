import react from '@vitejs/plugin-react'
import { readFileSync } from 'node:fs'
import { defineConfig, type ProxyOptions } from 'vite'

export default defineConfig(({ command, isPreview }) => {
  const cert = process.env.MARKETPILOT_DEV_TLS_CERT
  const key = process.env.MARKETPILOT_DEV_TLS_KEY
  const useTls = command === 'serve' && !isPreview && Boolean(cert || key)
  if (useTls && (!cert || !key)) throw new Error('Set both MarketPilot development TLS paths.')
  const proxy: ProxyOptions = {
    target: 'https://127.0.0.1:8444',
    secure: true,
    xfwd: false,
    configure(server) {
      server.on('proxyReq', (request) => {
        for (const header of ['forwarded', 'x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host', 'x-real-ip']) {
          request.removeHeader(header)
        }
      })
    },
  }
  return {
    plugins: [react(), useTls && {
      name: 'marketpilot-loopback-host',
      configureServer(server) {
        server.middlewares.use((request, response, next) => {
          if (request.headers.host === '127.0.0.1:8443') return next()
          response.statusCode = 421
          response.end('Use the configured loopback address.')
        })
      },
    }],
    server: useTls && cert && key ? {
      host: '127.0.0.1',
      port: 8443,
      strictPort: true,
      https: { cert: readFileSync(cert), key: readFileSync(key) },
      proxy: {
        '/api/v1/': proxy,
        '/health': proxy,
      },
    } : undefined,
  }
})
