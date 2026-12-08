# Synthetic creative image demo

Phase 2B.2 is a development-only demo. The private pilot image refuses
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
UUID, size and SHA-256 against the private volume. Encrypt those immutable
files and the manifest independently of the PostgreSQL archive. Keep an
authenticated receipt linking the manifest, database dump and revision.
This demo supplies verification helpers and an isolated rehearsal. It
does not automate media archive encryption or release.

A database-only restore marks sealed objects `unverified` and fences
in-flight jobs. The recovery hold continues to block startup. Verify a
restored volume against the manifest before any reviewed operator
reconciliation. A failed or missing verification cannot expose an image.
Cleanup handles cataloged tombstones and old staging objects with no
open reservation. It never touches raw paths supplied by users or
deletes ambiguous work. Use `scripts.creative_manifest.orphaned_keys` with
a quiesced store to identify unknown files before any operator cleanup.

DejaVu Sans 2.37 is bundled with its license in
`backend/app/creative_fonts`. The synthetic renderer uses Arabic shaping
and bidirectional layout without a platform font dependency.
