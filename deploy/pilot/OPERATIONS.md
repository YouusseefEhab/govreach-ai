# Monitoring and security audit

`GET /health` is lightweight liveness. `GET /ready` returns only `ready` or
`unavailable` and HTTP 503 on failure. It checks the database, exact
`4d3b0b857a12` revision, PostgreSQL recovery hold, essential storage and the
pilot API role and mail keyring. It uses a read-only PostgreSQL transaction
with a statement timeout. The supplied Nginx template returns 404 for
`/ready` on the client listener. Run the internal probe from the verified
ingress container, whose upstream address is trusted by the API. Substitute
the approved hostname and use the reviewed pilot Compose arguments.

```powershell
docker compose @PilotCompose exec -T ingress wget -qO- --header "Host: <pilot-host>" --header "X-Forwarded-For: 127.0.0.1" --header "X-Forwarded-Proto: https" http://api:8000/ready
```

SMTP delivery, off-host backup freshness and external reachability are
separate operator checks.

## Operator access

Run the additive migration through the reviewed one-shot job before API
startup. It grants the runtime role **INSERT only** on the audit table.
The mail role has no access. There is no tenant or browser audit access.
After validating the cluster identity, an authorized DBA can apply
[`observer.sql`](observer.sql) once with `psql -X --set ON_ERROR_STOP=1`.
Grant `marketpilot_observer` only to specifically approved named operator
logins. This role receives no writes, account data, payload columns, or
provider reservation identities. Limit and review membership in this
role, keep its credentials separate, and send monitor output only to an
operator-controlled destination. The DBA and schema owner remain trusted.

From `backend`, with a private loopback database connection and an external
password file, substitute your reviewed values in these commands.

```powershell
python -m scripts.pilot_monitor --port <private-port> --user <named-operator> --system-id <reviewed-cluster-id> --passfile <external-pgpass> --backup-receipt <external-backup-receipt>
python -m scripts.pilot_monitor --port <private-port> --user <named-operator> --system-id <reviewed-cluster-id> --passfile <external-pgpass> --audit-limit 50
```

The monitor verifies the role, cluster, database, and PostgreSQL major version.
The summary emits fixed counts and alert names. Audit mode explicitly
returns up to 200 event records with internal actor and business IDs.
Keep those records out of shared logs and dashboards. Store backup receipts
outside the repository with the same integrity controls as backup records.
The freshness check validates the receipt's revision, source and timestamp.
Actual off-host availability, integrity and decryptability require a drill.

| Signal | Initial alert threshold |
| --- | --- |
| Database | Any unready, unknown, wrong revision or recovery hold |
| Mail queue | Oldest unexpired pending job or due attempt reaches 5 minutes |
| Mail failures or ambiguity | Any failure in the past hour or any unresolved ambiguity, including overdue dispatch leases |
| Generation | Any quota denial in the past hour or a reservation past its review deadline |
| Authentication | At least 10 rate-limit denials in the past hour |
| Backup | Missing, invalid or at least one hour old |
| Audit health | Any `Security audit denial could not be recorded` warning |

Poll privately every minute. Investigate sustained denial rates and mail
backlogs with the on-call owner. Preserve ambiguous mail and quota fences
while reconciling with external evidence. A monitoring alert never changes
state. Report `unknown` for an unavailable query or store. Denial counts can
underreport if audit writes fail. The sanitized warning should be collected
and alerted separately.

## Audit policy and data lifecycle

Successful login, logout and revocation, business creation and initial owner
assignment, explicit content review, verification/recovery requests and
confirmations, restore invalidation, and retention changes are recorded
with their operation. Audit failure rolls back these writes. Invalid
credentials, bad account links, rate denials and quota denials preserve
their safe responses and try to write a denial after the original transaction.
Failure emits the fixed warning above. Unauthenticated attempts have no
actor ID. Public requests never attach a mailbox or disclose eligibility.
Review edits that reset a draft implicitly retain their existing behavior.

PostgreSQL records membership role changes and removals in the modifying
transaction. Initial owners created through the API have a known actor.
Direct operator provisioning, where approved, must add an explicit
`membership_created` event with the business ID in the same transaction.
Use separate named DBA access records for operator attribution. Database
operator events have no application user ID. Backup success evidence is
the protected backup receipt. Keep signed operator approvals and incident
records separately for actions outside the application, such as rotations
and ingress shutdown.

The audit schema has no secret, raw payload, session, IP, email, or free text
columns. IDs survive entity deletion for durable attribution. Define
retention and access reviews before real-user hosting. Existing retention
jobs preserve audit evidence. Preserve custody of audit data and encrypted
archives for the approved retention period. The additive migration leaves
existing records intact and starts with an empty audit history. Downgrade
requires stopped writers and an empty audit table. If evidence exists, take
a protected backup and follow forward recovery with the ingress still closed.
