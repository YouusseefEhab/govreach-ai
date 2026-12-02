# Private-pilot ingress template

This template is for isolated checks with synthetic data. Keep real users off
the stack until the private access path, operating procedures, and release have
been approved. The workstation setup still uses the root Compose file and its
existing database. This stack has a separate project and a fresh PostgreSQL
volume.

## Operator inputs

Copy [pilot.env.example](pilot.env.example) to an operator-managed location
outside this checkout. Replace all example values. Supply the matching
certificate chain and private key for the exact hostname. Use a CA your pilot
clients already trust or distribute the approved private CA through your normal
trust-management process. Provide three distinct, independently generated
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

Compose sets `APP_ENV=pilot` explicitly and passes `PILOT_PROCESS=api` or
`PILOT_PROCESS=migrate`. It mounts the selected role’s secret at
`PILOT_DATABASE_PASSWORD_FILE` and pins `PILOT_TRUSTED_PROXY_IP` to the nginx
address `172.30.240.2`. Check for overlap with the `172.30.240.0/28` upstream
subnet before creating the project. The upstream allocator starts at
`172.30.240.8`, outside the fixed proxy address. There is no fallback proxy or
database.
Pilot ignores workstation dotenv settings and rejects database URL overrides,
debug mode, registration, populated enrollment allowlists, SMTP, and Gemini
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
bootstrap role and two lower-privilege login roles on a fresh volume. The
one-shot job verifies the database and role, serializes upgrades, applies
Alembic, and checks the resulting revision. The API starts one worker and
requires the reviewed schema revision (`f42bc913a6e0` for this template) and
the restricted runtime role. Compose explicitly invokes the pilot entry point
so an older image without that module cannot start. Changing the password files alone will leave
credentials on an existing volume unchanged. Rotate them in PostgreSQL using
a separate approved runbook. Readiness should check `/health` over the
verified private HTTPS path after startup. Interactive API docs are disabled in
pilot.

Before an upgrade, stop ingress and the API, take a verified backup of the
**pilot** database, and run the matched migration and API image. Resume traffic
after verifying the schema and private route. Keep prior images by digest. A
rollback can use a previously approved tenant-enforcing build only when its
schema is compatible. The supported recovery path otherwise is an approved,
tested restore or forward fix. A Phase 1 worker must never receive pilot
traffic. Keep the stack stopped if compatible recovery is unavailable.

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
