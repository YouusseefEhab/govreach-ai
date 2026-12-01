# MarketPilot AI frontend

React + TypeScript + Vite application with English and Arabic interfaces and RTL
layout for Arabic. The signed-in workflow covers business selection, marketing
and legacy campaign management, bilingual text generation, and draft review.
See the [Phase 4 plan](PHASE_4.md) for the original frontend scope.

## Development

Use Node.js 24 and npm. Follow the [local HTTPS setup](../README.md#local-https)
to start FastAPI on port 8444 and Vite on port 8443. Both listen on loopback.
Set the TLS paths and `NODE_EXTRA_CA_CERTS` in the Vite process environment.
Browser requests use relative API URLs and the Secure HttpOnly session cookie.

The public routes are `/`, `/login`, `/register`, `/request-verification`,
`/verify-email`, `/forgot-password`, and `/reset-password`. The registration
form opens only when the backend reports pilot availability. Protected routes
are `/businesses`, `/campaigns`, `/campaigns/new`, and `/campaigns/:campaignId`.
Tenant pages validate the selected business against the current membership list.
Only the selected business ID is remembered in tab storage. The CSRF proof and
account link tokens are kept in memory. Provider keys stay server-side.

## Verification

```powershell
npm.cmd run lint
npm.cmd run build
node --test tests/*.test.mjs
```

Lint checks application source and Vite configuration, excluding dependencies.
Build includes TypeScript checking and produces ignored output in dist.
See the [project README](../README.md) for backend setup and isolated HTTPS
browser and Vite proxy verification.
