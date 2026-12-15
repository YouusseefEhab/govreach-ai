# Synthetic creative image and short-video demo

The creative workspace is a development-only demo. The private pilot image refuses
creative requests even if the demo flag is set. Registration must stay closed.
The only renderer is local, with no paid provider, USD reservation, upload
URL importer, or publishing adapter.

Use a disposable PostgreSQL 16 database and a private, task-specific directory
outside the checkout. On Windows, grant access only to the account running
the API and worker. On Linux, use a directory owned by that account with mode
`0700`. Use a local filesystem that supports atomic hard-link creation.
Do not use the developer database for this procedure.

From `backend`, configure the API and worker with the same environment.
Set `DATABASE_URL` explicitly to your dedicated `marketpilot_creative_demo`
database using `postgresql+psycopg` on `127.0.0.1:5432` with an explicit
database user and no query parameters. Verify the database name before
running Alembic. Keep connection credentials out of Git.

```powershell
$env:APP_ENV = 'development'
$env:AUTH_TRUSTED_ORIGIN = 'https://127.0.0.1:8443'
$env:CREATIVE_DEMO_ENABLED = 'true'
$env:CREATIVE_STORAGE_ROOT = '<private-directory-outside-the-repository>'
$env:AUTH_REGISTRATION_ENABLED = 'false'
$env:GEMINI_API_KEY = ''
python -m alembic upgrade head
python -m scripts.provision_creative_demo_owner
python -m app.creative_worker
```

The provisioning command is for synthetic development only. It requires
closed registration, disabled SMTP, and the current schema. It prompts for
an email and a hidden passphrase of at least 16 characters, creates a verified
local account, and refuses an existing account without changing it.
Sign in with the values you entered, then create a demo business in the UI.

The worker checks the exact schema revision and recovery hold. Start the
existing HTTPS API and Vite development servers with the same database and
creative settings. Use synthetic accounts and a marketing campaign. Open
**Creative**, save a plan, and select a locale and aspect ratio. Optionally
upload `backend/app/creative_fixtures/demo.png` or `demo.jpg` unchanged.
Queue an image, then approve or reject the resulting draft as the owner.
The output is marked synthetic. The fixture JPEG includes synthetic metadata
so that re-encoding can be verified.
An [Egyptian Arabic portrait example](../../backend/app/creative_fixtures/example-ar.png)
shows the deterministic renderer's output.

## Short video

Use a dedicated demo database upgraded to `8ea51c427b39` and a trusted local
Linux Docker engine on AMD64. On Windows, use Docker Desktop in Linux
container mode. The worker uses the local Desktop pipe on Windows and
`/var/run/docker.sock` on Linux. Keep the API independent of Docker access.
Treat the dedicated worker account and its daemon access as privileged on
the host. The codec containers receive neither the daemon socket nor the
worker's environment.

Preload the reviewed image once, before launching the API and worker with
video enabled. Runtime always uses `--pull=never`.

```powershell
docker pull docker.io/jrottenberg/ffmpeg@sha256:591aa91d5ca6724a79e2d5d0f99f411b32a5a394afe3ff328ce9785428c1519a
$env:CREATIVE_VIDEO_ENABLED = 'true'
```

Set the flag in both processes. Closed registration and the development
creative demo are required. Missing Docker support, a missing pinned image,
or an unexpected container configuration fails the render before dispatch.
The worker inspects seccomp, CPU, memory, swap and PID support and verifies
each container before starting it. The codec runs as UID/GID 65532 with no
capabilities, a read-only root, a disabled external network, and no mounts.
The caps are one CPU, 192 MiB of memory with no extra swap, 32 processes,
12 CPU seconds per codec invocation, 14 wall seconds for encode and 6 for
probe, and 10 MiB for MP4 bytes. The pipe-only codec receives fixed command
arguments and synthetic frames. An unconfirmed process-tree cleanup retains
the reservation. Use the container label `marketpilot.creative.job` when
investigating such a job.

For English, approve suitable campaign text before saving a plan, or save
an initial plan and use the owner-only English fields to save reviewed copy
in a new revision. For Egyptian Arabic, save suitable approved campaign text
or enter the Arabic headline and description in the plan. Choose
**Short video**, an aspect ratio and 6–15 seconds. Without a reference the
worker renders two template cards from the frozen copy. A normalized demo
fixture or an owner-approved generated PNG can appear on the second card.
The worker checks the reference's stored digest and eligibility again
before publication. Completed MP4s remain drafts until explicit owner
review. The preview supports native browser playback and seeking.

`CREATIVE_VIDEO_LIMITS` uses the same JSON structure as the image limits.
It defaults to 30, 60 and 120 video seconds per UTC day per user, business
and globally, with 1, 1 and 2 active jobs, respectively. It has a separate
durable policy digest. Failed or canceled requests retain their daily
units. A retry reserves new units and creates a separate job.

The pinned FFmpeg 8.1.3 build includes libx264 and reports `--enable-gpl`
and `--enable-nonfree`. FFmpeg identifies this build as nonredistributable.
Use the operator-preloaded image for local evaluation. Packaging the codec
requires a redistributable build and a license review. See
[FFmpeg licensing](https://www.ffmpeg.org/legal.html) and the
[FFmpeg image project](https://github.com/jrottenberg/ffmpeg).
Review current advisories before changing the pin. Verify any replacement
with the same isolation, playback and reproducibility checks.

For isolated tests, preload the same image and set
`MARKETPILOT_TEST_VIDEO=1` on the PostgreSQL and HTTPS browser commands in
the root README. Use `marketpilot_integration_test` on a disposable instance.
CI exercises only local template media and fake text and mail.

## Synthetic local image job routing

Pillow is the default. Stage 2 provides a fingerprinted deterministic fake
background process for one explicitly chosen synthetic business. The process
receives only a palette byte and a server-derived seed. The worker renders
copy and stores the finished PNG through the standard private draft workflow.
Fixture-assisted images and all video use the existing renderer.

Use the existing closed local demo on `https://127.0.0.1:8443` and PostgreSQL
`marketpilot_creative_demo` on `127.0.0.1:5432`. Use only synthetic campaign
data. Stop old workers before the isolated migration to `8ea51c427b39`.
Set these values on the current API and worker launchers:

```powershell
$env:APP_DEBUG = 'false'
$env:CREATIVE_IMAGE_BACKEND = 'local_fake'
$env:CREATIVE_LOCAL_IMAGE_BUSINESS_ID = '<synthetic business UUID>'
$env:CREATIVE_LOCAL_IMAGE_PROFILE = & .\.venv\Scripts\python.exe -c 'from app.creative_local_image import profile_digest; print(profile_digest())'
```

Run the fingerprint command from `backend`. Profile verification pins the
fake source, Pillow compositor, background contract, font, runtime versions,
and parameters. The referenced Stable Diffusion revision is provenance for a
future profile. Stage 2 loads only the built-in fake. Use the same profile and
business in both processes. Unknown profiles fail closed. Job creation and
retry keep their existing request bodies.

To roll back, stop the old API and workers and set `CREATIVE_IMAGE_BACKEND`
to `pillow` on both before restarting. This stops new profiled admissions.
Existing profiled jobs keep their routing and remain queued until canceled or
run by the matching profile. Previously admitted Pillow retries stay on
Pillow. A canceled profiled job can be retried only with its original profile
enabled. A lost worker or unconfirmed stop retains the global slot, including
after deleting the campaign or restoring a backup. Preserve the reservation
and its quota charge. Check `held_local_images` during recovery. Resolve process
state on the original host before any operator reconciliation. The schema is
forward-only and stays in place during a Pillow rollback.

### Stage 4A browser walkthrough

To watch the simulation without changing a running demo, follow the
[disposable PostgreSQL instructions](../../README.md#disposable-postgresql-and-browser-tests)
from a fresh PowerShell test terminal with Chrome, OpenSSL and the project
dependencies installed. Use the entire temporary container setup and cleanup
block. Replace just its pytest command inside the backend directory with

```powershell
$env:MARKETPILOT_E2E_IMAGE_WALKTHROUGH = '1'
try {
    .\.venv\Scripts\python.exe -m pytest -q -s --postgres-integration tests/browser_e2e.py
} finally {
    Remove-Item Env:MARKETPILOT_E2E_IMAGE_WALKTHROUGH -ErrorAction SilentlyContinue
}
```

Use only the new container's random loopback port. Never reuse an existing
test database URL. The harness starts an ephemeral HTTPS site, creates
synthetic users and campaigns, and steps the fake worker in the test schema.
Three automated Chrome scenarios run in a visible window. CI ignores the
walkthrough option. No separate demo server, credentials or GPU are needed.

1. As an owner or editor in **Shared Bakery**, open a synthetic marketing
   campaign, choose **Creative** and **Save creative plan**. Leave the
   reference empty and use the image format. **Generate AI Image** appears
   beside **Simulated AI image**. An uploaded bundled reference switches the
   action to **Queue image** for Pillow. **Queue video** uses the separate
   video workflow when enabled.
2. Generate once. The jobs list shows progress. Cancel a queued job or
   retry a failed or canceled job. Each retry uses quota. The first scenario
   deliberately fails one fake render, then retries and checks the private
   draft, owner rejection, viewer restrictions and cross-business denial.
3. For Egyptian Arabic, save a new plan with suitable approved Arabic text
   or enter both Arabic copy fields. Choose Arabic and generate. Check the
   private preview and approve it as owner.
4. In **Inspect version**, request changes with a reason, prepare a revision,
   change the aspect ratio and generate again. Compare the new draft with
   the still-approved original. The simulation label follows the saved job
   even if the current server mode later changes.

### Stage 4B.1 isolated CPU container walkthrough

This is a test harness only. Use a fresh PowerShell terminal at the repository
root with Docker Desktop Linux containers, Chrome, OpenSSL and the existing
project dependencies. Preload the pinned PostgreSQL image and a reviewed
[CPU fake build](../../local_ai_linux/README.md#build-and-run-the-fake-proof).
The fake image ID below identifies the validated local build. If unavailable,
stop and review the exact ID of a new **fake** build before using it. The
harness checks the image profile and sandbox labels and never pulls images.

```powershell
if ($env:MARKETPILOT_TEST_DATABASE_URL -or $env:CI) { throw 'Use a fresh local test terminal.' }
$env:MARKETPILOT_STAGE4B_FAKE_IMAGE = 'sha256:73eed53183379d02ac91ee09557bf27024408bd94a21a0a41258cb4af0525c73'
$env:MARKETPILOT_TEST_OPENSSL = 'C:\Program Files\Git\usr\bin\openssl.exe'
$env:MARKETPILOT_E2E_IMAGE_WALKTHROUGH = '1'
Push-Location backend
try {
    .\.venv\Scripts\python.exe -B -m pytest -q -s --tb=short -p no:cacheprovider tests/browser_e2e.py
    if ($LASTEXITCODE) { throw 'Stage 4B.1 verification failed.' }
} finally {
    Pop-Location
    Remove-Item Env:MARKETPILOT_STAGE4B_FAKE_IMAGE,Env:MARKETPILOT_E2E_IMAGE_WALKTHROUGH,Env:MARKETPILOT_TEST_OPENSSL
}
```

Do not supply `--postgres-integration`, a test database URL or Stage 3E
variables. This mode creates a new PostgreSQL container on a random loopback
port with a tmpfs data directory, checks the connected system identifier
and schema, and migrates on that connection. It uses ephemeral TLS, a private
temporary media root and synthetic accounts. No separate API or worker startup
is needed.

1. Watch Chrome sign in, create a bilingual marketing campaign and submit a
   simulated image job. The first CPU frame is deliberately rejected before
   composition. The failed job must have no draft.
2. The browser retries as a new job. Inspect the English PNG marked
   **Simulated AI image**. When prompted, click **Approve** within 90 seconds.
   Without that click the visible walkthrough stops. For automated regression
   only, set the walkthrough flag to `'0'` so Playwright performs the explicit
   owner click in headless Chrome.
3. Watch the owner request a revision, render the Arabic version in RTL,
   and compare both. The English version stays approved and the Arabic
   revision stays a draft. The viewer cannot approve or generate. A different
   business cannot fetch the PNG.

Each distinct admission runs through the normal quota and session checks and
one background worker. The worker checks the reservation, job, nonce and fence
before launching the CPU container. Neither the browser nor the server's test
HTTP routes select or start a container directly. Expect three confirmed
removals and sealed counts of 0, 1 and 1. If stop evidence is uncertain, keep
the disposable cluster and its hold for investigation. Do not retry a held job
or remove the cluster to clear a hold. The fixture uses tmpfs, so preserve
evidence before any host restart.

#### Future browser GPU authorization (proposal only)

The [Stage 3E contract](../../local_ai_linux/STAGE3E-APPROVAL.md#obtaining-and-verifying-the-authorization)
authorizes specific backend pytest cases only. Its signatures cannot authorize
browser execution. The fake harness above must never accept a model or a real
GPU adapter. A future, separately reviewed launcher would need all of the following.

- Resolve the exact image's full-layer scan, CVE disposition, driver and WSL
  exposure, model provenance, safety checker and sandbox evidence. Verify two
  distinct Ed25519 trust anchors through the independent review system.
- Define a separate signing domain and exact browser case. Both the independent
  security reviewer and project owner must sign the same canonical payload
  binding the final commit, profile, image, model and wheel pins, host, Docker
  daemon, disposable PostgreSQL container/system/endpoint, private root, ledger,
  synthetic tenant, actor, campaign, immutable plan, locale, ratio, expiry
  and total wall budget including cleanup. Bind a single request nonce and
  atomically associate it with one job and one fenced dispatch.
- Verify live identity before writes and consume the signed claim durably
  before launch. No retry, cancellation test, second language, or revision
  under that claim. A crash burns it. Keep approval material and Docker access
  outside the browser. Require the existing session, CSRF, quota, safety,
  watchdog, confirmed-stop, and private sealing checks. Preserve unresolved
  holds. Show a single private draft for a human owner decision. No publishing.

## Advanced review

Restart the backend after updating the checkout, even when Vite has already
loaded the new frontend. Check `https://127.0.0.1:8444/ready` for schema readiness.
The `/health` response only confirms that a process is answering requests.
An older API can still serve private previews and basic review while the
frontend waits for the current backend to support inspection and comparison.

Open **Inspect version** on a completed draft. Video storyboard cards show
the saved plan copy, palette, reference image and planned timing. Select a
scene to seek the private video and capture a rendered still in the browser.
The seek control pauses playback. The storyboard describes the saved plan.
The video and captured stills show the encoded result.

Choose two images or two videos in **Compare versions** to see the rendered
previews and differences in saved copy, format settings, status and plan
revision. A rendered-files difference indicates different sealed bytes.
Generate a new version to change an approved output.

Owners can **Request changes** with a private plain-text reason. Review
history records the decision, actor and time. The latest pre-upgrade
decision is marked as historical. Earlier decisions that were never recorded
cannot be reconstructed. An editor or owner can **Prepare revision** from
that request, adjust settings or save a new plan, and queue a separate draft
under the usual quota. The source version and its approval are preserved.
Campaign deletion retires the campaign catalog and its review history.

`CREATIVE_LIMITS` accepts a JSON object overriding the defaults
`user_daily=10`, `business_daily=30`, `global_daily=80`, `user_active=1`,
`business_active=2`, `global_active=4`. Use the same policy for all API
and worker processes. Different policies fail closed after the first
admission. Counts are UTC-day work units. Each logical request reserves
one unit. Only confirmed local completion releases a running slot.

An expired lease with execution started is ambiguous. The worker never
retries or clears it automatically. Inspect process evidence with the
worker stopped before any manual reconciliation. No reviewed release
tool for ambiguous slots ships with this demo. Cancel or retry confirmed
terminal jobs from the workspace. Each explicit retry is a new work unit.

## Storage and recovery

Only exact bundled fixture bytes reach the upload decoder. This is the
fail-closed boundary while a resource-bounded, network-disabled untrusted
media sandbox and scanner are unverified. Fixture decode and local render
use Pillow. The renderer is time-bounded in a subprocess with a scrubbed
environment. This profile supports no real-user media.

Keep the writer and cleanup worker stopped while taking a media manifest.
`scripts.creative_manifest.build_manifest` verifies each sealed object's
UUID, size and SHA-256 against the private volume and marks MP4 entries
with their media type. Both formats use the legacy hex UUID and `.png` suffix
on disk. The media endpoint supplies the catalog MIME type. Keep the private
filenames intact for both formats.
Encrypt those immutable
files and the manifest independently of the PostgreSQL archive. Keep an
authenticated receipt linking the manifest, database dump and revision.
This demo supplies verification helpers and an isolated rehearsal. It
does not automate media archive encryption or release.

A database-only restore marks sealed objects `unverified` and fences
in-flight jobs. The recovery hold continues to block startup. Verify a
restored volume against the manifest before any reviewed operator
reconciliation. A failed or missing verification keeps media private.
Cleanup handles cataloged tombstones and old staging objects with no
open reservation. It never touches raw paths supplied by users or
deletes ambiguous work. Use `scripts.creative_manifest.orphaned_keys` with
a quiesced store to identify unknown files before any operator cleanup.

DejaVu Sans 2.37 is bundled with its license in
`backend/app/creative_fonts`. The synthetic renderer uses Arabic shaping
and bidirectional layout without a platform font dependency.
