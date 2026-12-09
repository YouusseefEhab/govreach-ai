# Private-pilot release gates

Run `python scripts/check_pilot_release.py <full-candidate-sha>` from the
repository root. It verifies the candidate against a clean local worktree,
reports external controls as `UNKNOWN` and exits with `NO-GO` until an
authorized release owner completes a separate signoff. A local run or a
synthetic demonstration can never approve hosting.

Record the exact SHA, API and ingress image digests, review date, operator,
evidence links held privately, and decision. Treat a missing, failed, or
unverified required control as **NO-GO**.

| Control | Required evidence |
| --- | --- |
| Candidate | Reviewed, clean full commit SHA and immutable image digests built from the same SHA. Check provenance for every image. |
| Hosted CI | Successful checks for that exact SHA, including security scanner, dependency audit, PostgreSQL and HTTPS browser. Satisfy branch protection and review any advisory warnings. |
| Database and rollout | Dedicated PostgreSQL 16 database, exact revision `2ce1d2470fb9`, validated role grants and no recovery hold. Compare an internal readiness result with independently inspected identity and schema. |
| Runtime environment | Pilot API, mail and migration profiles, explicit runtime roles, private operator access, registration disabled, and live Gemini disabled. Reject developer or generic startup profiles for pilot data. |
| HTTPS and firewall | Correct private DNS, approved client access path, trusted certificate chain and hostname, recorded expiry and renewal ownership, HTTP and direct API/database access denied from client and external networks. Verify from allowed and denied hosts. |
| Account recovery | Verify durable queue, bounded retry, encrypted envelopes and key custody. Rehearse account recovery and outage response with approved synthetic mailboxes. Obtain explicit approval before real delivery. |
| Backups | Protected, recent off-host copy, verified version and digest, isolated restore rehearsal with recovery hold and session invalidation. Record measured recovery time and data-loss window. |
| Secrets and access | Named authorized operators, protected secrets and keys, least privilege, documented rotation and revocation drills, no persistent secrets in build artifacts or logs. |
| Operations | Named security and operations owners sign dated approval for this candidate and environment. Review alert routing, on-call coverage, audit retention, known risks, shutdown and rollback plans. |

## Dependency policy

The pilot serves a static Vite build. `BrowserRouter` and declarative
client routes have no server-side route discovery, RSC handlers, or
Framework Mode serialized data endpoints. React Router 7.18.4 was in
range for [GHSA-2rq8-3rm6-2w8f](https://github.com/advisories/GHSA-2rq8-3rm6-2w8f)
and [GHSA-qhgm-jj2j-75wj](https://github.com/advisories/GHSA-qhgm-jj2j-75wj).
The 7.18.5 patch addresses both and preserves the existing router mode.
The Python pins also include Certifi 2026.10.19, OpenTelemetry API 1.45.2,
and pyasn1 0.6.5 for the TLS trust-store and decoder advisories.

CI blocks high or critical npm runtime findings and findings in the pinned
Python set. Its complete npm lockfile report includes build and test tools.
Lower-severity runtime and development-only findings require review before
release, with exact advisory, package and dependency scope, reachability
evidence, owner and review expiration recorded for each acceptance. Build
tools still run with CI trust, so development scope alone is insufficient
for acceptance. Advisory service failures block the checks. No advisory
is currently excluded. Image, operating-system and externally managed
infrastructure vulnerabilities require separate evidence.

## Stop, recover, and roll forward

1. For suspected compromise or unsafe release, close client ingress,
   stop the API and mail worker, and restrict administrative access to the
   incident owner. Disable outbound mail or generation access at its
   control plane if applicable. Preserve logs, receipts, encrypted backups,
   and database evidence. Keep ambiguous outbox and quota holds intact.
2. Identify affected credentials and versions. Revoke active sessions and
   action links using approved recovery procedures. Rotate database,
   administrative, ingress, mail and other affected credentials in their
   respective stores. Follow the [mail procedures](README.md#account-mail) and
   [recovery runbook](RECOVERY.md) for key overlap, re-encryption or
   invalidation, and backup decryption custody. Reissue certificates
   from the approved trust chain when indicated. Revalidate all consumers.
3. Allow startup only through the mandatory pilot entry point with the
   reviewed image digest and dedicated role. The deploy identity supplies
   pilot secrets only to verified images. Keep older or unfamiliar images
   off pilot networks and deny them runtime credentials. Restrict
   orchestration access and use an image allowlist controlled by the
   release owner. The database startup guard enforces the exact release
   revision and privileges. Never start a historical develop-mode or
   unscoped binary with pilot data or reuse its credentials.
4. Roll back an artifact only to a verified secure build compatible with
   the current schema and control contracts. Keep ingress closed if none
   exists. The audit migration preserves historical data and refuses to
   drop existing evidence. Rehearse restoring a compatible archive into
   a separate held database, reconcile credentials and evidence, and
   migrate forward with the reviewed job. Use matching reviewed recovery
   tooling for archives from revision `93ce5b102a7d` before schema-forward
   work. Preserve the original archive and audit evidence separately.
5. Recheck the gates with two-person review before returning traffic.
   A successful drill or health probe does not replace operational signoff.
