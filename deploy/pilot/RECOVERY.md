# Private-pilot backup and disaster recovery

This procedure is scoped to MarketPilot's dedicated PostgreSQL 16 pilot cluster.
The recovery script uses an explicitly identified loopback connection. Run it
in an approved database operator environment on the database host or inside
the dedicated database network namespace. Use matching PostgreSQL 16 client
tools, OpenSSL 3 with CMS AES-GCM support, Python, and the backend's dependencies.
Keep PostgreSQL off published interfaces. Keep registration, live Gemini, and
real SMTP disabled during rehearsal and recovery.

## Responsibilities

| Operator | Responsibility |
| --- | --- |
| Database | Identify the source and disposable target, create the encrypted archive, restore in isolation, compare the inventory, and run bounded retention. |
| Security | Control decrypt-key access, verify the independent archive receipt, reconcile credentials and membership changes, and review mail and provider evidence. |
| Release | Verify the tenant-enforcing build and schema, check smoke tests and signoffs, control routing and runtime credentials, and approve removal of the recovery hold. |

## Backup and off-host custody

1. From an independently authenticated inventory, obtain the pilot PostgreSQL
   cluster's system identifier and local port. Confirm `current_database()`
   is `marketpilot_pilot` and `SELECT system_identifier FROM pg_control_system()`
   matches the recorded identifier. Use a dedicated backup role with CONNECT,
   schema USAGE, read access to the tables and sequences, and permission to read
   the cluster identifier. Keep the maintenance role used for retention separate.
2. Provide a private external libpq passfile for that role, with mode `0600`
   on Linux. Provide the approved external RSA recipient certificate. The
   backup process only needs the certificate. The security operator keeps the
   matching private key in separate custody.
3. From `backend/`, run the command with operator-provided values. The output
   file must be new and outside the checkout.

```sh
python -m scripts.pilot_recovery --port "$PILOT_PORT" --user "$BACKUP_ROLE" \
  --system-id "$PILOT_SYSTEM_ID" --passfile "$BACKUP_PASSFILE" backup \
  --archive "$ENCRYPTED_ARCHIVE" --recipient-cert "$RECIPIENT_CERT"
```

The tool uses one exported repeatable-read snapshot for both its inventory and
`pg_dump`. It encrypts the custom archive stream with CMS AES-256-GCM and
RSA-OAEP with SHA-256. The archive is published only when both tools succeed.
Only ciphertext is written to the backup file. Record the tool's SHA-256,
source system identifier, revision, row counts, spend and unresolved job counts
in an independently authenticated operator record. Also record the snapshot
time, recipient certificate fingerprint, release version, and operator identity.
The digest must come from that authenticated record when a restore is requested.
Keep the receipt separate from the archive's storage and access controls.

Copy the ciphertext to approved access-controlled, versioned off-host storage.
Verify its digest after transfer. Keep one separate immutable copy. Review the
proposal to retain 30 daily archives and 12 monthly archives against privacy,
contractual and cost requirements before enabling automatic deletion. Record
every transfer, read, restore and purge. Monitor last successful and
independently verified off-host backup, archive size, free capacity, and drill
outcomes. Rotate recipient certificates with documented overlap. Retain and
test access to the old private keys for as long as their archives are retained.
Keep keys separate from the storage account and its credentials. Loss of the
matching private key makes its archives unrecoverable.

The rehearsal implementation holds the authenticated plaintext archive in
process memory. The encrypted file limit is 256 MiB. Size and memory should
be monitored before reaching that limit. Larger backups require a separately
reviewed streaming restore or protected scratch workflow.

## Restore into a disposable cluster

1. Provision a fresh PostgreSQL 16 cluster on an isolated disposable host or
   container, with its own system identifier, empty data directory, and
   loopback-only access. Initially create only the normal PostgreSQL system
   databases and `marketpilot_restore_rehearsal`. Give the dedicated operator
   ownership of this database. Verify the server identity independently, then
   set the database comment to `marketpilot-disposable-restore-target` in that
   cluster. Keep application, mail and ingress services stopped and their
   connection roles unprovisioned. This encompasses protected WAL or physical
   restore rehearsals as well, which require a separate approval path.
2. The security operator verifies the archive against the independent digest
   and makes the certificate and matching private key available temporarily to
   the database operator. Use a separate external passfile for the rehearsal.
3. From `backend/`, run the restore with the target and source system IDs
   supplied independently.

```sh
python -m scripts.pilot_recovery --port "$REHEARSAL_PORT" --user "$RESTORE_ROLE" \
  --system-id "$REHEARSAL_SYSTEM_ID" --passfile "$RESTORE_PASSFILE" restore \
  --archive "$ENCRYPTED_ARCHIVE" --sha256 "$VERIFIED_ARCHIVE_SHA256" \
  --source-system-id "$BACKUP_SOURCE_SYSTEM_ID" --recipient-cert "$RECIPIENT_CERT" \
  --key "$RECIPIENT_PRIVATE_KEY"
```

The script refuses any other database name or cluster with additional
databases, a mismatched identity, existing data, other target connections, or
a missing disposable marker. It verifies the digest, decrypts and authenticates
the entire archive, and has `pg_restore` read its table of contents before it
sets the recovery hold. The hold is a database comment that stays with the
database if renamed. The actual restore uses a single transaction, with source
ownership and grants excluded. It validates the reviewed Alembic revision,
essential tables and foreign keys, row counts and the quota ledger. A failed
restore after the hold was set stays held. Discard that disposable cluster
through the verified disposal process and start with another fresh target.
The tool has no overwrite or release command.

Compare the returned inventory with the independently held receipt. Verify
representative authorized campaigns, target audiences, reviewed drafts and
history, tenant permissions, and the absence of cross-tenant reads. Compare
historical reservation IDs privately where possible. A logical archive
contains application data and database objects. Recreate operator roles and
tenant-enforcing service grants using the reviewed release configuration.
Never point an unauthenticated Phase 1 build at the restored cluster.

## Reconcile and release

On restore the script revokes all unrevoked sessions, consumes all unused
account-action links, and disables every restored account that was still
enabled. It preserves previous revocation, consumption, and disable timestamps.
It cancels queued and preflight mail jobs, marks interrupted dispatches
ambiguous, preserves previous ambiguous evidence, and clears held envelopes.
There is no automatic replay of pre-restore mail. Existing membership roles are
restored as historical state and remain subject to security reconciliation.
The pilot API and mail worker reject startup while the database is on hold.

- **Security operator:** Reconcile from independently retained incident records,
  account-disable and revocation records, password resets, verified mailbox
  changes, business ownership changes, and removals or role changes after the
  snapshot. Confirm tenant membership and roles individually. Keep uncertain
  accounts disabled. Arrange approved fresh credentials and mailbox verification
  before re-enabling affected users. Discard all pre-restore cookies and links.
  Rotate service credentials as appropriate. Use a reviewed keyring rollout
  for new messages. Review ambiguous mail with the relay operator using job IDs,
  timestamps and outcome evidence only. Keep addresses, tokens, ciphertext and
  keys out of operational logs and tickets.
- **Database and security operators:** Reconcile cumulative spend, quotas, policy
  fingerprint and unresolved reservation IDs against independent provider
  usage and dispatch records after the recovery point. The tool validates that
  the singleton ledger equals the sum of the recovered irreversible charges.
  It never frees or deletes unresolved reservations. When external evidence is
  incomplete, keep generation disabled and retain conservative accounting.
  Quota reconciliation requires an independently reviewed maintenance procedure.
- **Release operator:** For real recovery, keep the cluster isolated while
  provisioning reviewed service roles and reconnecting under the official
  database name. Confirm the hold remains in place after a rename. Verify
  schema, permissions and fake-provider smoke results. Require recorded
  database, security and release approvals before the database owner clears the
  comment and enables the approved tenant-enforcing service and private
  routing. This repository provides no automated promotion or hold removal.

Use forward schema migrations from a known supported revision under the
same isolation and approval gates. This tool validates revision
`93ce5b102a7d`. Verify a compatible archive and release before migrating
forward from earlier data. For rollback, prefer a tested restore to a separate
cluster over a destructive downgrade. The outbox downgrade requires an empty
queue and the quota downgrade protects nonempty ledgers.

## Retention

```sh
python -m scripts.pilot_recovery --port "$PILOT_PORT" --user "$MAINTENANCE_ROLE" \
  --system-id "$PILOT_SYSTEM_ID" --passfile "$MAINTENANCE_PASSFILE" retain --limit 250
```

The command runs one bounded pass using PostgreSQL time and skips rows held by
other transactions. The limit is per operation, with a maximum of 1,000.
Each operation has its own transaction. Review a failed run before retrying,
since earlier batches may have committed. Repeat scheduled passes to drain a
backlog and monitor counts, duration, failures and queue age.

| Records | Policy |
| --- | --- |
| Sessions | Delete expired or revoked rows after seven days of grace. |
| Account-action tokens | Delete expired or consumed rows after seven days of grace once no outbox row references them. This protects the outbox evidence from the token foreign-key cascade. |
| Auth rate-limit buckets | Delete elapsed buckets after one hour of grace. |
| Expired queued or preflight mail | Clear the envelope and mark expired. Preserve valid queued and preflight jobs. |
| Dispatch with elapsed lease or link expiry | Clear the envelope and retain an ambiguous evidence row. |
| Ordinary terminal mail | Delete after 30 days past both token expiry and last update. |
| Ambiguous mail and generation reservations | Preserve for investigation. The retention tool does not delete these records or release generation slots. |

Confirm the proposed production schedules and windows with the responsible
operators. Data in backups and WAL has a separate storage lifecycle.

## Recovery objectives and verification

Proposed objectives are **RPO at most one hour** and **RTO at most four hours**.
They require operational approval and timed exercises. Measure RPO from the
latest independently verified and restorable off-host recovery point. Measure
RTO from incident declaration through validation, reconciliation and approved
traffic restoration. Periodic logical backups alone do not provide
point-in-time recovery. If continuous recovery is needed, configure encrypted
base backups and continuous WAL archiving under separate access controls.
Monitor WAL lag, missing segments, recovery timeline and retention coverage.
Test recovery to a selected timestamp in isolation, apply the same hold and
credential rules, and confirm the resulting ledger and security evidence.

The opt-in synthetic drill is `python -m pytest -q tests/recovery_drill.py`
from `backend/`. Set `MARKETPILOT_RECOVERY_DRILL_CONFIG` to a fixture JSON
object with `source` and `target` records. Each contains `port`, `user`,
`system_id` and an external `passfile`. Supply two fresh disposable clusters
with database names and markers `marketpilot_pilot` and
`marketpilot-disposable-backup-source`, and
`marketpilot_restore_rehearsal` and `marketpilot-disposable-restore-target`.
On Windows the fixture can include a `containers` mapping from those database
names to disposable Docker container names
`marketpilot-drill-<hex>-source` and `marketpilot-drill-<hex>-target`.
The harness checks their PostgreSQL identities before using their native
client tools. Set `MARKETPILOT_TEST_OPENSSL` to the local OpenSSL executable
when it is outside PATH. Use unique container names, ephemeral loopback
ports, synthetic passfiles and fixture certificates, and remove only the
containers and temporary files created for the drill.

The routine PostgreSQL tests exercise bounded retention, authentication,
redemption, active fake mail and concurrent cleanup independently of the
archive drill. Never rehearse against `govreach` or load workstation dotenv
settings in the recovery tools.
