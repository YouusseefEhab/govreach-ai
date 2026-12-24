# MarketPilot AI

[![CI](https://github.com/YouusseefEhab/govreach-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/YouusseefEhab/govreach-ai/actions/workflows/ci.yml)

MarketPilot AI is a graduation-project prototype for an AI-powered marketing
agency platform for small businesses. It supports marketing and legacy
traffic-safety campaigns, with Egyptian Arabic and English drafts verified
through the fake-provider workflows.
Generated content stays in draft until reviewed. Approval does not publish it or
imply government endorsement.

## Current capabilities

- Tenant-scoped campaign CRUD with pagination and validation.
- English and Egyptian Arabic marketing drafts with five editable copy fields and a local Qwen campaign plan.
- Legacy traffic-safety packages retain the five original fields and curated WHO provenance.
- Generation history and original campaign/request snapshots.
- Partial editing and independent approval/rejection of each language.
- Edited packages reset to draft for another review.

The React frontend provides an English/Arabic interface with RTL layout in Arabic.
It supports campaign creation and listing, text generation, history, draft editing,
and review. The frontend restores a session and offers verified business
selection. The backend authorizes each private request against current
membership and role.

The [private-pilot ingress template](deploy/pilot/README.md) describes the separate
same-origin HTTPS stack and the checks required before admitting real users.

## Legacy GovReach identifiers

- Docker retains `govreach-postgres` and optional `govreach-redis`. Local
  PostgreSQL retains the `govreach` database and user for existing setups.
- The CI badge points to the existing `YouusseefEhab/govreach-ai` GitHub repository.
- The archived graduation plan, Phase 3 evaluation, Phase 4 plan, and original
  seal files retain the former branding as project history. The existing
  `/logo.png` URL still serves the original seal for direct references. The
  storage diagnostic retains its original label on its rolled-back test row.

## Technology and architecture

| Area | Stack |
| --- | --- |
| API | Python 3.12, FastAPI, Pydantic |
| Database | PostgreSQL 16, SQLAlchemy, Alembic |
| AI | Local Ollama Qwen3 4B for development marketing, offline tests by default, live Gemini disabled |
| Frontend | React, TypeScript, Vite |
| Verification | pytest, API diagnostics, build/lint |

```mermaid
flowchart LR
  UI[React frontend] --> API[FastAPI routes]
  API --> Services[Services]
  Services --> Repos[Repositories]
  Repos --> DB[(PostgreSQL)]
  Services --> Sources[Curated source catalogue]
  Services --> Adapter[Text-provider interface]
```

Redis is an optional legacy Compose service. Sessions, authentication rate limits,
and generation reservations use PostgreSQL. The default stack starts PostgreSQL only.

## Windows 11 development setup

Install Git for Windows, Python 3.12, Node.js 24 with npm, and Docker Desktop with
Linux containers. Open PowerShell and confirm `py -3.12 --version`,
`node --version`, `npm.cmd --version`, and `docker compose version`.

```powershell
git clone --branch feature/marketpilot-phase2 https://github.com/YouusseefEhab/govreach-ai.git marketpilot-ai
Set-Location marketpilot-ai
# For a fresh checkout only. Preserve an existing .env and database.
if (-not (Test-Path -LiteralPath '.env')) {
    $localDbPassword = [guid]::NewGuid().ToString('N')
    $template = Get-Content -LiteralPath '.env.example' -Raw
    [IO.File]::WriteAllText((Join-Path $PWD '.env'), $template.Replace('replace-local-db-password', $localDbPassword))
    Remove-Variable localDbPassword, template
}
docker compose up -d postgres
docker compose exec -T postgres pg_isready -U govreach -d govreach
```

Run the readiness check again if PostgreSQL is still starting. The developer
service listens on `127.0.0.1:5432`. The template uses the same URL-safe password
in `MARKETPILOT_DEV_DB_PASSWORD` and `DATABASE_URL`. Compose applies its
password only when it creates a new database volume. Keep the connection string
for an existing volume. Use `docker compose --profile legacy up -d redis` only
for separate legacy work that needs Redis.

From the repository root, install the pinned dependencies, apply migrations to
your development database, and privately provision a local account. The account
command prompts for a mailbox and passphrase, refuses non-local targets, and
leaves existing accounts intact.

```powershell
Set-Location backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -c constraints.txt
.\.venv\Scripts\python.exe -IB scripts/pillow_backport.py windows "$env:TEMP\marketpilot-pillow-build" --install
.\.venv\Scripts\python.exe -m pytest -q tests/test_pillow_backport.py
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m scripts.provision_local_owner
Set-Location ..\frontend
npm.cmd ci
Set-Location ..
```

Use the venv executable directly. The temporary [Pillow ImageMath backport](local_ai_linux/STAGE3E-APPROVAL.md)
requires x64 CPython 3.12.10, MSVC 14.50.35717 and Windows SDK 10.0.26100.0
on Windows. Stop on any build, hash or test failure. On x86-64 Linux use
CPython 3.12, `.venv/bin/python`, Docker and the `linux` build option.
No macOS backport is verified. A plain install of the upstream requirements
alone still contains the affected binary. Reapply and verify the backport
after replacing Pillow. Keep pilot deployment disabled.

### Local HTTPS

Each developer uses a personal development CA and loopback certificate. Install
[mkcert](https://github.com/FiloSottile/mkcert) on Windows with
`winget install --exact --id FiloSottile.mkcert`, then open a new PowerShell.
Run the following once per workstation.

```powershell
$tlsDir = Join-Path $env:LOCALAPPDATA 'MarketPilot\tls'
$env:CAROOT = Join-Path $tlsDir 'ca'
New-Item -ItemType Directory -Force -Path $tlsDir, $env:CAROOT | Out-Null
mkcert -install
mkcert -cert-file (Join-Path $tlsDir 'loopback.pem') -key-file (Join-Path $tlsDir 'loopback-key.pem') 127.0.0.1
```

Keep CA and key files outside the checkout. The certificate needs an
`IP:127.0.0.1` subject alternative name. Browser trust comes from the installed
development CA. Node separately needs that CA in `NODE_EXTRA_CA_CERTS`.

From the repository root in the backend terminal:

```powershell
$tlsDir = Join-Path $env:LOCALAPPDATA 'MarketPilot\tls'
$env:AUTH_TRUSTED_ORIGIN = 'https://127.0.0.1:8443'
$env:AUTH_REGISTRATION_ENABLED = 'false'
Set-Location backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8444 --no-proxy-headers --ssl-certfile (Join-Path $tlsDir 'loopback.pem') --ssl-keyfile (Join-Path $tlsDir 'loopback-key.pem')
```

From the repository root in a second terminal:

```powershell
$tlsDir = Join-Path $env:LOCALAPPDATA 'MarketPilot\tls'
$env:MARKETPILOT_DEV_TLS_CERT = Join-Path $tlsDir 'loopback.pem'
$env:MARKETPILOT_DEV_TLS_KEY = Join-Path $tlsDir 'loopback-key.pem'
$env:NODE_EXTRA_CA_CERTS = Join-Path $tlsDir 'ca\rootCA.pem'
Set-Location frontend
npm.cmd run dev
```

Open [MarketPilot AI](https://127.0.0.1:8443), sign in, and create your business.
Vite only accepts the exact loopback host and proxies relative API URLs to
Uvicorn on port 8444 using validated TLS. It strips forwarding headers. The
backend sees the loopback peer for rate limiting. Use
[FastAPI docs](https://127.0.0.1:8444/docs) to inspect the schema and send
authenticated browser requests through the frontend origin. Live generation
returns a controlled error. Use the fake workflow under [Verification](#verification)
to exercise generation.

| Symptom | Check |
| --- | --- |
| Docker cannot connect or port 5432 is occupied | Start Docker Desktop and inspect `docker compose ps`. Preserve the existing volume and identify the process using the port. |
| PostgreSQL rejects the login | Check that `DATABASE_URL` matches the password of the initialized volume. Changing a Compose environment value does not rotate a database password. |
| Browser shows a certificate error or Vite returns 502 | Verify the loopback SAN, matching key, browser CA trust, backend port 8444, and `NODE_EXTRA_CA_CERTS` in the terminal that started Vite. |
| Login returns 403 | Check the exact `https://127.0.0.1:8443` origin and use the Vite frontend. |
| Login has no eligible account | Provision the private local account after migrations. Signup is closed by default. |

### Configuration reference

| Environment | Database and HTTPS | Accounts and generation |
| --- | --- | --- |
| Developer-local | Root `.env`, loopback Compose PostgreSQL, personal local CA, exact Vite origin | Private local account provisioning, signup and SMTP off, live Gemini disabled |
| Isolated test / CI | SQLite by default. Explicit `MARKETPILOT_TEST_DATABASE_URL` selects disposable PostgreSQL. Browser tests use an ephemeral certificate and loopback services | Synthetic accounts and fake AI and mail. The proxy smoke refuses the developer database |
| Restricted pilot | Separate PostgreSQL, an approved HTTPS origin, a trusted proxy, and operator-managed secrets | The pilot profile keeps signup and paid generation closed. The checked-in mail service uses fake delivery |
| Production | Separate managed database, TLS termination, trusted proxy identity, backups, and secret management | Signup off by default. Production readiness and paid generation require separate approval |

`DATABASE_URL` is required by the API and Alembic. Set
`AUTH_TRUSTED_ORIGIN` before serving browser authentication. Settings are read
from the project-root `.env`, and process variables take precedence. Redis, JWT,
and OpenAI variables are legacy entries which can be omitted. Existing files
containing them continue to load.

| Optional backend settings | Purpose and defaults |
| --- | --- |
| `AUTH_IDLE_TIMEOUT_SECONDS`, `AUTH_ABSOLUTE_TIMEOUT_SECONDS` | 1800 and 43200 seconds. Idle must not exceed absolute. |
| `AUTH_REGISTRATION_ENABLED`, `AUTH_PILOT_EMAILS` | `false` and an empty JSON array. Isolated registration tests can opt in with synthetic allowlisted addresses. |
| `AUTH_MAIL_KEYRING_FILE` | External versioned encryption keyring. Required in pilot API and mail processes. Without it, account link requests fail closed. |
| `AUTH_VERIFICATION_TTL_SECONDS`, `AUTH_RESET_TTL_SECONDS` | 1800 and 900 seconds. |
| `AUTH_LOGIN_LIMIT`, `AUTH_REGISTRATION_LIMIT`, `AUTH_VERIFICATION_LIMIT`, `AUTH_RECOVERY_LIMIT` | Optional JSON objects using `window_seconds`, `per_ip`, and `per_account`. See [authentication](#authentication-and-tenant-access) for defaults. |
| `GENERATION_LIMITS` | Optional JSON object. See [generation limits](#generation-limits-and-cost-reservations). |
| `MARKETING_TEXT_PROVIDER`, `OLLAMA_TIMEOUT_SECONDS` | Defaults to `ollama` in development. Use `disabled` to turn it off. Request timeout defaults to 90 seconds, maximum 120. Pilot marketing generation stays disabled. |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_TIMEOUT_SECONDS`, `GEMINI_COST_BOUND` | Keep the key empty and the cost bound unset. These settings cannot enable live dispatch. |

The Compose file and local provisioning command are for loopback development.

## API overview

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/health` | Application responsiveness |
| GET / POST | `/api/v1/campaigns` | List/create campaigns |
| GET / PATCH / DELETE | `/api/v1/campaigns/{id}` | Read/edit/delete campaign |
| POST | `/api/v1/campaigns/{id}/generate-text` | Generate and save drafts |
| GET | `/api/v1/campaigns/{id}/contents` | Read generation history |
| GET / PATCH | `/api/v1/contents/{id}` | Read/edit/review package |

Campaign deletion also removes its generated content. Generation uses the stored
campaign language. Legacy traffic-safety requests supply an audience and can set
the tone:

```json
{
  "audience": "السواقين والركاب في مصر",
  "tone": "informative"
}
```

Marketing campaigns accept `{}` to use the stored target audience. An explicit
`audience` overrides it for that draft. Both generation paths reject obvious
credentials in provider-bound input with HTTP 422 before reserving, sending
input, or saving drafts. Screening handles copied whitespace and common header
formats and rejects structures that exceed its depth, node, or byte limits.
The same screening protects generated output before persistence.
Pattern matching can miss secrets and personal information. Keep
sensitive data out of all generation inputs. Existing snapshots are preserved.
If historical data contains a credential, revoke or rotate it, restrict
snapshot access and exports, and arrange scoped cleanup under the retention policy.

Marketing sends campaign text, offer, audience, channels, brief, language, and
tone. Legacy sends title, objective, domain, audience, tone, languages, and
selected source material. The adapter adds system instructions and an output
schema. History keeps the workflow's existing input snapshot and provenance.
Provider failure logs contain exception types and numeric status codes.

Store approved prices, percentage promotions, and explicit guarantee terms in the
offer summary. The API rejects drafts with certain unsupported amounts,
promotions, and guarantees with HTTP 502 and saves no packages from that request.
The checks cover common EGP and USD formats and selected English and Arabic
phrases. They cannot verify all claims, phrasing, or offer conditions. Human
review is still required before publication.

Structured budget fields stay out of marketing prompts and snapshots. Budget
details pasted into free text may still be sent to the provider or saved in a
snapshot. Keep internal budgets out of the brief and other generation inputs.

Provider failures return controlled errors. A lost client connection does not
prove server cancellation; inspect saved history before submitting again.

### Local marketing drafts on Windows

Run Ollama, the API and any authorized visual worker as the same local Windows
user. The API accepts only the loopback listener at `127.0.0.1:11434` and the
installed `qwen3:4b` Q4_K_M digest
`359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7`.
It does not pull models, use environment proxies, follow redirects or retry.
Keep this local service private. Do not expose it through Vite or a tunnel.

If Ollama is already running, check it first. Only when starting a dedicated
Ollama process, use these process-local settings in its PowerShell window.

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11434'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
ollama serve
```

From the repository root in a separate PowerShell window, check the listener
and pinned model without loading it. The optional test sends four synthetic
bilingual campaigns through authenticated FastAPI and disposable SQLite.

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m scripts.check_ollama
$env:MARKETPILOT_TEST_OLLAMA = '1'
try {
    .\.venv\Scripts\python.exe -m pytest -q -s tests/test_ollama.py::test_local_campaign
} finally {
    Remove-Item Env:MARKETPILOT_TEST_OLLAMA
}
```

In a marketing campaign choose English, Arabic or both. For precise product
names supply both wordings in **Offer summary**, for example
`Green ceramic mugs | مجات سيراميك خضرا`. Choose **Generate draft**. Inspect
both languages for incorrect translations, invented claims and unnatural dialect.
The five additional fields are read-only proposals. Approving text never runs
an image or video model. Edit the brief and regenerate to revise the plan.
Snapshots include the original offer, model digest, duration, token counts
and available device memory before and after generation when measurable.
These samples do not measure peak memory.

The text worker and authorized visual worker share the exclusive
`~/.marketpilot-stage3b/gpu.hold` marker. A busy slot fails immediately.
Qwen requests unload on completion and checks the loaded-model list before
release. A visual launch independently checks this list under the same hold.
On an uncertain timeout or crash preserve the marker and reservation for
operator investigation. Never manually clear them to retry. This coordinates
MarketPilot processes only. Keep other GPU clients closed.

The immutable visual protocol supports a coffee cup and abstract shapes.
Real product rendering accepts only the fixed synthetic coffee offer in
the reviewed fixture. Other products fail closed instead of receiving an
abstract substitute. Any real test needs a fresh signed scope covering the
changed build. Existing image and FFmpeg reviews stay private. AnimateDiff
is deferred until a genuine product image passes visual review.

### Generation limits and cost reservations

`GENERATION_LIMITS` accepts a JSON object. Fields omitted from the object use
these private-development defaults.

| Field | Default |
| --- | ---: |
| `user_requests_per_day` | 20 |
| `business_requests_per_day` | 60 |
| `global_requests_per_day` | 200 |
| `user_concurrency` | 2 |
| `business_concurrency` | 3 |
| `global_concurrency` | 6 |
| `spend_ceiling_microusd` | 5000000 |
| `review_after_seconds` | 300 |

Revision `f42bc913a6e0` adds the shared ledger. All workers must use the same
PostgreSQL database and quota policy. Admission serializes on one database row,
checks all limits, and commits the reservation before any provider request.
Admission locks the user, session, membership, and campaign before the quota
row, then rechecks session expiry. The provider runs with no application
database transaction or row locks. Slot release uses a separate transaction.
Before saving, generation reacquires the authorization locks, checks expiry and
permissions, and saves the complete draft package in one transaction.
Daily request quotas reset at midnight UTC. Only daily quota denials include
`Retry-After`. Concurrency and cumulative spend denials return HTTP 429 with
no predictable retry time. Missing storage, incompatible worker policies, and
an unavailable provider cost bound return HTTP 503. A zero spend ceiling
disables generation.

The live Gemini adapter returns HTTP 503 before reserving a slot or creating an
SDK client. Existing `GEMINI_COST_BOUND` settings are accepted for compatibility
and cannot enable live calls. Enabling Gemini requires an independently
verified maximum charge for the exact model and billing tier. That bound must
cover the full request including system instructions, user text, structured
schema and provider overhead, plus all billed output and thinking, fixed fees,
rounding and surcharges. The application byte limit protects resource usage.

Offline transport tests exercise one candidate, a 3000-token output setting,
and low thinking for the configured Gemini adapter. The adapter disables
automatic continuation, tool calls, and retries, and permits one HTTP POST
through its request hook. These controls are separate from billing verification.
Fake-provider reservations exercise accounting without a provider charge.
Ollama incurs no API fee. Each admitted local attempt reserves one micro-USD
against the existing cumulative ceiling because the ledger requires a positive
amount. This is internal accounting only. Daily and concurrent limits still apply.
Reservations accumulate across days and are kept
after errors, timeout, client disconnect, revocation, or failed persistence.
A confirmed terminal result releases the concurrency slot. A crash or ambiguous
provider outcome keeps the slot. `review_after_seconds` marks an outstanding
reservation for review and never expires it automatically. Manual slot release
is disabled. Investigate the worker and provider outcome while leaving the
reservation held. A future recovery workflow must independently verify worker
fencing or cancellation and terminal provider status while preserving the
charge and daily count. Keep the shared ledger intact during investigation.

Downgrade of `f42bc913a6e0` requires an online check of an empty ledger. Spend
history or a reservation, including an unresolved slot, blocks downgrade.
Preserve the authoritative ledger and fence generation workers before schema
maintenance.

Stop all generation workers before changing policy or pricing. Verify the new
limits, keep the cumulative charge, and clear only
`generation_quota_state.policy_digest` for row `id=1` before the restart. The
first new admission pins the new policy. Stop older API versions during rollout
and preserve the ledger across backup and recovery. SQLite supports disposable
single-host development and tests. Use a single shared PostgreSQL database
for multiple workers.

### Authentication and tenant access

**Keep this intermediate build private.** Closed-pilot registration defaults to
off in every environment. The browser supports login, business selection,
verification, and recovery.

For isolated auth testing, set `AUTH_TRUSTED_ORIGIN` to the exact HTTPS origin
serving the API client, such as `https://127.0.0.1:8443`, without a trailing
slash. Login stays disabled while this setting is unset. Use a same-origin HTTPS
deployment or local TLS proxy. If TLS terminates at a proxy, configure the ASGI
server to accept the forwarded scheme only from that trusted proxy. The auth
and tenant routes require HTTPS, including on loopback. Serve the frontend and
API from the same browser origin. The client uses relative URLs.

| Method | Endpoint | Contract |
| --- | --- | --- |
| POST | `/api/v1/auth/login` | Send JSON `email` and `password` with the trusted `Origin` and `X-MarketPilot-Login: 1`. Returns safe user fields and a CSRF token and sets a host-only `Secure`, `HttpOnly`, `SameSite=Lax` cookie. |
| GET | `/api/v1/auth/me` | Reads the session cookie and returns the session. A successful request renews the idle deadline up to the absolute deadline by default. Use `?renew_idle=false` for a check without renewal. |
| POST | `/api/v1/auth/logout` | Send the trusted `Origin` and `X-CSRF-Token` with the cookie. Revokes the current session, clears its cookie, and returns `204`. |
| GET | `/api/v1/auth/capabilities` | Returns one boolean, `registration_enabled`. True requires the configured HTTPS origin, the explicit pilot flag, an allowlist, and mail configuration. |

The server defaults to a 30-minute idle timeout and 12-hour absolute timeout.
`AUTH_IDLE_TIMEOUT_SECONDS` and `AUTH_ABSOLUTE_TIMEOUT_SECONDS` configure those
limits. Login and session reads include UTC `idle_expires_at`,
`absolute_expires_at`, and `server_time` alongside the user and CSRF token.
The browser derives the remaining time from the earlier deadline and counts
request latency against it. It keeps the credential in the cookie and the CSRF
proof in memory.

Startup, tab resume, back-forward restoration and cross-tab revalidation
use the non-renewing check. The workspace stays hidden while a resumed
document verifies the session, and no session polling runs in the background.
The workspace then rebuilds its private cache and local form state.
A stale CSRF proof triggers revalidation. The user can retry a rejected
mutation afterward. The server still checks every protected request. An
unexpected server-side revocation or deadline change is picked up on the
next request or lifecycle check. Keep cookies, auth headers, and login bodies
out of proxy logs and tracing. Routine cleanup of expired session rows is
deferred.

#### Closed-pilot account lifecycle

These endpoints require HTTPS, the exact trusted `Origin`, JSON, and
`X-MarketPilot-Account: 1`. An emailed token authorizes confirmation without a
signed-in session. The existing CSRF header is required for session-authenticated
writes, including logout.

| POST endpoint under `/api/v1/auth` | JSON fields | Result |
| --- | --- | --- |
| `/register` | `email` | `403` while registration is closed. Isolated fake-mail tests exercise the eligible signup workflow. |
| `/verification/request` | `email` | Generic `202` for eligible, ineligible, and unknown addresses. |
| `/verification/confirm` | `email`, `token`, `password` | Verifies the mailbox and sets the first usable password. Returns `204`. |
| `/password-reset/request` | `email` | Generic `202`. Only active, verified accounts receive a reset link. |
| `/password-reset/confirm` | `email`, `token`, `password` | Sets the new password, revokes all sessions, and returns `204`. |

The pilot profile requires `AUTH_REGISTRATION_ENABLED=false`. Testing the
registration flow requires a nonempty `AUTH_PILOT_EMAILS` JSON array of
synthetic addresses. Registration accepts an email address only. The mailbox
holder sets the password during verification. Existing unverified accounts and
their sessions cannot sign in or use private APIs until mailbox verification.
Use bare ASCII addresses with a dot-atom local part and a multi-label DNS
domain. Allowlist entries containing whitespace, Unicode, display names, quoted
local parts, multiple mailboxes, or duplicate normalized addresses fail
configuration validation. Account lookup and uniqueness remain
case-insensitive. The app cannot enroll separate mailboxes that differ only
by case, even if a mail provider distinguishes them. Enrollment sends to the
exact approved spelling. Verification resends and password resets send to the
exact stored mailbox. Unsupported or inconsistent stored addresses require
operator correction before links can be sent.
New passwords must be 15 to 128 characters and pass a small built-in common
password check. Passwords are hashed with Argon2id.

Account verification and recovery requests commit a token digest and encrypted
delivery job before returning the generic `202`. A separate worker delivers the
message. A keyring or queue write failure returns a generic `503`. Later delivery
failures do not change the public response. Synthetic development and tests use
fake mail. The [private-pilot mail runbook](deploy/pilot/README.md#account-mail)
describes isolated worker setup, leases, key rotation, and recovery.

PostgreSQL account-link requests use a 300 ms lock timeout and a 1.5 second
per-statement timeout during enqueue. A timeout returns the same redacted
`503` and leaves the request unaccepted. Healthy eligible and unknown
mailboxes receive the same `202`. Account-specific contention can still produce
observable timing and status differences. The path does not promise
constant-time responses.
Verification and reset links default to 30 and 15 minutes respectively, controlled
by `AUTH_VERIFICATION_TTL_SECONDS` and `AUTH_RESET_TTL_SECONDS`. The confirmation
pages remove the fragment before rendering and keep its contents in memory
until use or navigation. Keep fragments, passwords, and
request bodies out of frontend telemetry and logs. Confirm SMTP and the client
flow before enabling registration.

Confirmation first checks the submitted link without row locks. For an
eligible link, it locks the user before the token, rechecks account eligibility
and token validity, and consumes the token, changes the password, and revokes
sessions in one transaction.

The API uses atomic PostgreSQL counters shared by all workers. Set
`AUTH_LOGIN_LIMIT`, `AUTH_REGISTRATION_LIMIT`, `AUTH_VERIFICATION_LIMIT`, or
`AUTH_RECOVERY_LIMIT` as JSON objects with `window_seconds`, `per_ip`, and
`per_account`. Defaults are a 900-second window with respective IP/account
limits of 30/8, 10/3, 20/5, and 20/5. Request and confirmation use separate
buckets. Limits apply before account processing and return `429` with
`Retry-After`. An unavailable counter store fails closed with `503`.

The application uses only the ASGI client IP. At ingress, strip incoming
forwarding headers and set the trusted forwarding values. Configure Uvicorn's
`--forwarded-allow-ips` for the explicit proxy addresses and block direct traffic
to the app server. For direct TLS without a proxy, use `--no-proxy-headers`.
Schedule retention cleanup of expired rows in `auth_rate_limit_buckets`
(epoch seconds) and `account_action_tokens` (UTC timestamp). Fixed-window rate
limits can allow bursts across window boundaries. Redis is unnecessary for this
limiter.

| Method | Endpoint | Access |
| --- | --- | --- |
| GET | `/api/v1/businesses` | List the signed-in user's businesses and roles. |
| POST | `/api/v1/businesses` | Create a business and its first owner membership in one transaction. Display names can be shared by different businesses. |
| GET | `/api/v1/businesses/{business_id}` | Read a profile as a member. |
| PATCH | `/api/v1/businesses/{business_id}` | Update a profile as an owner. |

Send `X-Business-ID` with a business UUID on every campaign and content request.
The server verifies membership and assigns new campaign ownership. When a
business is inaccessible, its `404` includes
`X-MarketPilot-Error: business_access_denied`. The browser discards that
workspace and reloads memberships. A missing campaign or draft still returns
`404` without that header. Send the
trusted `Origin` and session-bound `X-CSRF-Token` with business, campaign, and
content writes. Viewers can read. Editors can also create and edit campaigns,
generate content, and edit text, which returns the package to draft. Owners can
also delete campaigns and explicitly change review status.

The API returns `401` for a missing or invalid session, `400` for a missing or
invalid business selector, `403` for insufficient permission or failed Origin
and CSRF checks, and `404` for inaccessible or missing resources. Historical
campaigns with no business are quarantined, along with their generated content.
Private responses carry `Cache-Control: no-store`.

Generation releases its database transaction during the provider call and then
rechecks access before saving. Revocation can block persistence, while a request
already sent to the provider can still consume quota. Before deploying, replace
all Phase 1 API workers and block access to their old ingress paths. An older
binary exposes unscoped routes and must stay behind a private boundary during
rollback. Phase 2A.5 adds Alembic revision `d7b43a09f3ce` for account tokens and
shared authentication rate limits.

## Verification

From `backend`, run the default test suite and dependency check. This suite
starts with isolated SQLite configuration and ignores the developer dotenv.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
```

From `frontend`:

```powershell
node --test tests/*.test.mjs
npm.cmd run lint
npm.cmd run build
```

Build runs TypeScript first and writes ignored output. From the repository root,
run `.\backend\.venv\Scripts\python.exe scripts\check_repository.py`.
The scanner checks Git candidates and rejects staged local credentials and
backup file types before reading them as source. Keep local backups in
`db-backups/` or outside the checkout.

### Disposable PostgreSQL and browser tests

Use a separate PostgreSQL 16 container and the exact database name
`marketpilot_integration_test`. Run the following from the repository root in
a test terminal. It creates a new named container with a random loopback port.
It stops only the container ID it created. The developer Compose database and
volumes are separate from this procedure.

```powershell
$testName = "marketpilot-test-$([guid]::NewGuid().ToString('N'))"
$testId = docker run -d --rm --name $testName --publish '127.0.0.1::5432' --env POSTGRES_USER=marketpilot_test --env POSTGRES_PASSWORD=isolated-test-only --env POSTGRES_DB=marketpilot_integration_test postgres:16
if ($LASTEXITCODE -ne 0 -or $testId -notmatch '^[a-f0-9]{64}$') { throw 'Could not start disposable PostgreSQL.' }
try {
    $binding = docker port $testId '5432/tcp'
    if ($LASTEXITCODE -ne 0 -or $binding -notmatch '^127\.0\.0\.1:(\d+)$') { throw 'Expected a loopback test port.' }
    $testPort = $Matches[1]
    $ready = $false
    for ($attempt = 0; $attempt -lt 30 -and -not $ready; $attempt++) {
        docker exec $testId pg_isready -h 127.0.0.1 -U marketpilot_test -d marketpilot_integration_test | Out-Null
        $ready = $LASTEXITCODE -eq 0
        if (-not $ready) { Start-Sleep -Seconds 1 }
    }
    if (-not $ready) { throw 'Disposable PostgreSQL is still unavailable.' }
    $env:MARKETPILOT_TEST_DATABASE_URL = "postgresql+psycopg://marketpilot_test:isolated-test-only@127.0.0.1:${testPort}/marketpilot_integration_test"
    Push-Location backend
    try {
        .\.venv\Scripts\python.exe -m pytest -q -s --postgres-integration tests/test_auth.py tests/test_tenant_migration.py tests/test_tenant_authorization.py tests/test_marketing_integration.py tests/test_account_lifecycle.py tests/test_generation_quota.py tests/browser_e2e.py tests/dev_setup_smoke.py
        if ($LASTEXITCODE -ne 0) { throw 'Isolated verification failed.' }
    } finally {
        Pop-Location
    }
} finally {
    Remove-Item Env:MARKETPILOT_TEST_DATABASE_URL -ErrorAction SilentlyContinue
    docker stop --time 5 $testId | Out-Null
}
```

The test URL must use `postgresql+psycopg`, an explicit user and port, a
loopback host, and the exact test database name. Query parameters are rejected.
Each PostgreSQL fixture validates the connected database and its new test schema
before migrating. Fixture cleanup removes the schema it created.

For browser tests, install frontend dependencies and an installed Chrome or
Edge. Chrome is the default. Use `$env:MARKETPILOT_E2E_BROWSER = 'msedge'`
in PowerShell to select Edge. The harness also
accepts `chromium` after installing Playwright's bundled Chromium. OpenSSL must
be available. If Git for Windows provides it, use:

```powershell
$env:MARKETPILOT_TEST_OPENSSL = 'C:\Program Files\Git\usr\bin\openssl.exe'
```

Set the browser and OpenSSL variables before running the disposable container
block. GitHub Actions installs bundled Chromium on Ubuntu and runs the browser
and proxy tests with PostgreSQL and fake AI and mail. The browser suite covers
session expiry, BFCache, tenant switching, review, and request races. The test
HTTPS certificate and browser results stay in pytest's temporary directory.

### Clean-checkout smoke

Use the disposable PostgreSQL block above, with the local Vite and Uvicorn
servers stopped. Replace its pytest invocation with:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -s --postgres-integration tests/test_setup_configuration.py tests/dev_setup_smoke.py
```

The smoke parses a copy of the root template, migrates a new PostgreSQL schema
to `e81b74ac290d`, and starts temporary FastAPI and Vite listeners on ports
8444 and 8443. It checks TLS trust through the real proxy, the health endpoint,
closed registration, authenticated business and campaign creation, and fake
bilingual generation. It refuses occupied ports and confirms a per-run marker
before sending authenticated requests. The fixture stops its processes and
removes its schema and temporary TLS files.

The standalone API diagnostic and evaluation scripts also require the explicit
test database URL. To run them, set both `DATABASE_URL` and
`MARKETPILOT_TEST_DATABASE_URL` to the disposable test URL in a test terminal.
Run Alembic against that verified disposable target, then use
`python -m scripts.check_generation_api` from the backend venv. The diagnostic
uses fake generation and rolls back test rows. New fake evaluation captures stay
under the ignored `data/tmp/evaluation-runs/` directory.

## Evaluation and limitations

The three-topic pilot produced six structurally valid bilingual drafts. Every
topic required editorial corrections. Sources record supplied context, not
automatic sentence-level verification. See the [pilot report](backend/PHASE_3_EVALUATION.md)
for measured durations, raw evidence, proposed corrections, and limitations.
The review was Codex-assisted, not an independent human benchmark.

Never commit real credentials, private campaign data, or production exports.

## Documentation

- [Documentation index](docs/README.md)
- [Phase 2: campaign CRUD](backend/PHASE_2.md)
- [Phase 3: text generation and review](backend/PHASE_3.md)
- [Phase 3: pilot evaluation](backend/PHASE_3_EVALUATION.md)
- [Phase 4: frontend plan](frontend/PHASE_4.md)
- [Contribution guide](CONTRIBUTING.md)
- [Security guidance](SECURITY.md)

No project license has been selected. Do not assume an open-source license from
the repository's visibility.
