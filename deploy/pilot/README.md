# Private-pilot ingress template

This template is for isolated checks with synthetic data. Keep real users off
the stack until the private access path, operating procedures, and release have
been approved. The workstation setup still uses the root Compose file and its
existing database. This stack has a separate project and a fresh PostgreSQL
volume.

Use the [release gates](RELEASE.md) to record the private-pilot decision and
the [operations runbook](OPERATIONS.md) to configure private monitoring.

## Operator inputs

Copy [pilot.env.example](pilot.env.example) to an operator-managed location
outside this checkout. Replace all example values. Supply the matching
certificate chain and private key for the exact hostname. Use a CA your pilot
clients already trust or distribute the approved private CA through your normal
trust-management process. Provide four distinct, independently generated
URL-safe ASCII passwords of 32–128 characters using letters, digits, `_` and
`-`. On Windows, write one ASCII password per file with no BOM or trailing
newline. Restrict host access to these files
and grant the minimum read access needed by the container process. Compose file
secrets are bind-backed in a local deployment. Test the effective permissions
for API UID/GID 10001, the PostgreSQL initialization user, and the nginx master
on the target host.

| Operator variable | Required value |
| --- | --- |
| `PILOT_CANONICAL_HOST` | Exact lowercase DNS hostname. The template derives the trusted `https://` Origin from it. Use port 443 and omit a port from the authority. |
| `PILOT_CLIENT_CIDR` | One approved RFC1918 IPv4 CIDR, with the host bits set to zero. nginx applies it to the actual TCP peer. |
| `PILOT_TLS_CERT_FILE` | External certificate chain in PEM format. |
| `PILOT_TLS_KEY_FILE` | External PEM private key matching that chain. |
| `PILOT_DB_BOOTSTRAP_PASSWORD_FILE` | External file for the PostgreSQL initialization identity. |
| `PILOT_DB_MIGRATOR_PASSWORD_FILE` | External file for the dedicated schema owner. |
| `PILOT_DB_RUNTIME_PASSWORD_FILE` | External file for the API database role. |
| `PILOT_DB_MAIL_PASSWORD_FILE` | External file for the restricted mail-worker database role. |
| `PILOT_MAIL_KEYRING_FILE` | External account-mail encryption keyring, mounted only into the API and mail worker. |

Compose sets `APP_ENV=pilot` explicitly and passes `PILOT_PROCESS=api`,
`PILOT_PROCESS=migrate`, or `PILOT_PROCESS=mail`. It mounts the selected role’s secret at
`PILOT_DATABASE_PASSWORD_FILE` and pins `PILOT_TRUSTED_PROXY_IP` to the nginx
address `172.30.240.2`. Check for overlap with the `172.30.240.0/28` upstream
subnet before creating the project. The upstream allocator starts at
`172.30.240.8`, outside the fixed proxy address. There is no fallback proxy or
database.
Pilot ignores workstation dotenv settings and rejects database URL overrides,
debug mode, registration, populated enrollment allowlists, and Gemini
credentials or cost configuration. The trusted Origin must match the canonical
HTTPS host. Development remains the default when no profile is selected.

## Isolated startup

Run from the repository root with Docker Compose 2.17 or later and BuildKit,
after replacing the operator file path. Use only
the reviewed Phase 2 build for both the API and migration job. Check every
command succeeds before proceeding.

```powershell
$PilotEnv = 'C:/operator/marketpilot/pilot.env'
$PilotCompose = @('--env-file', $PilotEnv, '-f', 'deploy/pilot/compose.yml', '-p', 'marketpilot-private-pilot')
docker compose @PilotCompose --profile maintenance config --quiet
docker compose @PilotCompose build api ingress
docker compose @PilotCompose up -d --wait db
docker compose @PilotCompose run --rm migrate
docker compose @PilotCompose up -d --no-deps --no-build api ingress
docker compose @PilotCompose ps
```

The dedicated database is `marketpilot_pilot`. PostgreSQL initializes the
bootstrap role and three lower-privilege login roles on a fresh volume. The
one-shot job verifies the database and role, serializes upgrades, applies
Alembic, and checks the resulting revision. The API starts one worker and
requires the reviewed schema revision (`2ce1d2470fb9` for this template) and
the restricted runtime role. Compose explicitly invokes the pilot entry point
so an older image without that module cannot start. Changing the password files alone will leave
credentials on an existing volume unchanged. Rotate them in PostgreSQL using
a separate approved runbook. Readiness should check `/health` over the
verified private HTTPS path after startup. Interactive API docs are disabled in
pilot.

Before an upgrade, stop ingress, the API, and the mail worker, take a verified backup of the
**pilot** database, and run the matched migration and API image. Resume traffic
after verifying the schema and private route. Keep prior images by digest. A
rollback can use a previously approved tenant-enforcing build only when its
schema is compatible. The supported recovery path otherwise is an approved,
tested restore or forward fix. A Phase 1 worker must never receive pilot
traffic. Keep the stack stopped if compatible recovery is unavailable.

See [Backup and disaster recovery](RECOVERY.md) for encrypted archives,
disposable restore, recovery hold, reconciliation, and retention.

## Private HTTPS path

The template publishes zero host ports. The client network can reach nginx
only. nginx has a second network shared with the API. PostgreSQL and the
migration job use the database network, which nginx cannot join through the
template. The inner hops use private Docker networks on one trusted host.
Reassess transport security before adapting the template to multiple hosts.
Use a dedicated host. Docker host administrators and services granted access
to these networks are inside the infrastructure trust boundary.

For a disposable check, attach a test client container to the project’s
`clients` network, give nginx the canonical DNS alias on that network, and
choose a test CIDR covering only the intended peer range. Trust the fixture CA
or certificate in the test client. Verify Host/SNI rejection, the denied peer,
authentication and rate limiting over HTTPS, and that client-network probes
cannot connect to the API or database IPs. Use a fresh project name and
disposable volume for every run.

Before admitting real users, a separate reviewed VPN or private connector must
route to nginx over HTTPS, preserve the source IP nginx actually sees, and keep
the app and database interfaces inaccessible. Use private DNS and the external
certificate for the approved hostname. A NAT or proxy which multiplexes users
behind one address will share one rate-limit bucket. Check the actual client
identity from both an approved and a denied network before relying on per-IP
limits. Avoid forwarding-based identity fallbacks. A real deployment also
requires approval of firewall rules and internet exposure, certificate renewal,
monitoring, secrets rotation, and backup/restore. This template makes none of
those host or cloud changes.

## HTTP security

nginx rejects unknown TLS names and noncanonical HTTP hosts, uses TLS 1.2/1.3,
enforces the client CIDR, and caps request bodies at 128 KiB. It overwrites
forwarded scheme and client address from its own connection, strips other
forwarding headers, and passes the browser `Origin` through. The API recognizes
these values only from the exact raw proxy peer over the internal HTTP hop. It
enforces canonical Host again and uses the resulting client address for
per-IP auth limits. Pilot offers no cross-origin CORS allowance. The existing
session and CSRF checks still enforce the browser Origin and session-bound
write proof. Cookies remain `__Host-`, `Secure`, `HttpOnly`, `SameSite=Lax`,
and `Path=/`, with no `Domain` attribute.

The static app and API responses use `Cache-Control: no-store`. The CSP
restricts scripts and connection targets to the same origin, permits inline
styles used by React, and disallows embedding, plug-ins, and external form
targets. Frame denial, MIME sniffing protection, a no-referrer policy,
restricted device permissions, and HSTS are set at nginx. Access logging on
both hops is off. Review metrics and diagnostics separately before enabling any
additional logging, and keep headers, credentials, and bodies out of telemetry.

## Account mail

The checked-in mail service is opt-in and fake-only. Use it for a fresh isolated
project with synthetic users. It simulates acceptance without emitting email or
logging the contents. Automated tests use an in-memory fake to inspect links.
The pilot profile keeps registration and live Gemini disabled.

```powershell
docker compose @PilotCompose --profile mail up -d --no-deps --no-build mail
```

The CLI uses `APP_ENV=pilot PILOT_PROCESS=mail python -m app.pilot` in the
container and verifies the database identity, privileges, and revision before
polling. When upgrading an existing **pilot** database created before this
revision, mount the new mail-role password file, start only the database, and
provision the role before running the migration job. This step preserves any
existing mail-role password. Fresh pilot volumes create the role automatically.

```powershell
docker compose @PilotCompose exec -T db sh /opt/marketpilot/database.sh mail-role
docker compose @PilotCompose run --rm migrate
```

Supply an external ASCII JSON keyring in the form
`{"active":"v1","keys":{"v1":"<43-character unpadded base64url key>"}}`.
Use independently generated 32-byte keys, unique version labels, and restricted
read permissions. Pilot processes require the exact Linux path
`/run/secrets/mail_keyring` on a read-only mount. Use a regular file owned by
root or the service UID, with mode `0400`, `0440`, `0600`, or `0640`.
Group read requires a service group. For example, make the file `0440` with
owner root and group 10001. On Windows, use Linux containers with the secret
stored on a Linux filesystem, such as the WSL filesystem. An NTFS bind mount
that reports broad permissions fails validation. The API encrypts each
recipient and link token with AES-256-GCM
and a fresh nonce. Associated data binds the envelope to the job, purpose,
independent token digest, and key version. The migrator and PostgreSQL do
not receive the keyring. Keep it separate from database backups, logs, image
build contexts, and frontend configuration.
The pilot build contexts allowlist individual runtime files. Update the
appropriate allowlist when adding a runtime source or asset. The repository
guard detects supported keyring-shaped JSON under ordinary filenames as well.
It does not identify arbitrary, fragmented, or encoded secret formats.

Workers claim rows with PostgreSQL `FOR UPDATE SKIP LOCKED` and commit a
90-second lease and random claim ID. The worker can select and update delivery
state and read the eligibility view, which exposes only job IDs. It has no
direct reads or writes on users, tokens, sessions, campaigns, or tenant tables.
Account writes lock the user before tokens and sessions and update outbox rows
last. Workers lock only outbox rows. SMTP runs with no database transaction
held. Keep host clocks synchronized.

An expired preflight claim can be recovered. Immediately before connecting
to SMTP, the child commits the separate `dispatching` state, after checking the
claim, token eligibility, and PostgreSQL clock. It checks eligibility again
before submitting the message. A `dispatching` job is never automatically
redispatched after expiry or an uncertain result. It becomes `ambiguous` for
investigation. Completion requires a matching, unexpired claim under row lock.

The worker makes at most four transport attempts, with delays of 15, 30, and
60 seconds after confirmed retryable failures. Permanent rejection ends the job.
The child inherits an absolute deadline derived at claim time, capped at 30
seconds. Both wall and monotonic clocks bound the budget, including process
startup. The parent kills and reaps the child on timeout. The Linux child
installs an independent timer and spawns no descendants. The ambiguous policy
also covers process suspension and supervisor death. A relay may still act on
an earlier SMTP submission, and relay acceptance does not establish inbox
delivery. Confirming a valid link invalidates siblings and cancels their
preflight jobs. A transport already authorized can deliver an unusable link.

Monitor aggregate job status, oldest due job, leases past their deadline, and
counts of failed and ambiguous outcomes. Keep recipients, tokens, and
ciphertext out of telemetry. A worker clears envelopes when it reaches a
terminal state. After an extended outage, restart the worker to clear expired
envelopes. Schedule approved, batch-limited cleanup on the dedicated pilot
database for old terminal rows and expired account-action tokens. Token-row
deletion also removes linked job metadata. Treat backups and WAL as sensitive
because they can retain earlier ciphertext.

For rotation, distribute the new version to the worker alongside prior
versions, then switch the API’s active version. Recreate containers when
replacing a bind-mounted key file. Retain old versions until their queue items
have finished or expired under the retention policy. A missing version
temporarily delays a job. Missing keys and corrupt envelopes remain queued
until recovery or token expiry, without consuming transport attempts.
Exhaustion or expiry requires a fresh request. A lost key cannot recover
encrypted mail. If a key may have
been compromised, stop delivery, revoke outstanding affected account tokens,
clear their envelopes through the approved maintenance procedure, and rotate
before allowing new requests. Restore procedures must account for active
tokens, queue state, and matching keys before enabling delivery.

Real SMTP requires separate approval. A reviewed override must set
`AUTH_MAIL_TRANSPORT=smtp`, mount the credential JSON at
`AUTH_MAIL_SMTP_FILE` for the mail worker only, and connect only that service
to an approved private relay path. The credential JSON accepts `host`, `sender`,
`username`, `password`, and optional `port` (465). The transport requires
authenticated implicit TLS and certificate validation. Enforce destination and
port restrictions at the relay connector and verify actual egress on the target
host. The template's internal `mail_relay` network provides no external route.
`AUTH_SMTP` inline settings are rejected. Handle bounces in the approved
mail provider's operations process. Investigate ambiguous deliveries before
any manual recovery and use a new user request when a replacement is needed.

The outbox migration refuses an offline downgrade or a downgrade with any
remaining queue rows. Keep the current build or use the approved restore
procedure during rollback. If a compromised key version cannot be mapped to
every affected backup record, treat all still-valid account links as exposed
and revoke them before resuming delivery.
