# Private local MVP browser authorization

This is an optional policy for one synthetic demonstration on the reviewed
Windows laptop. Independent assessments remain advisory evidence in this mode.
The normal browser policy still requires two signatures. Backend-only grants
are separate. Normal application servers have no GPU route.

## Decisions before signing

Read [the restricted-scan assessment and host evidence](STAGE3E-APPROVAL.md)
and the private December 18 reports. The assessment records 214 component
rows across 101 advisory IDs. It is a dated assessment, not current clearance.
The dispositions below apply only while the reviewed constraints hold.
Decline if any exposure is unacceptable, the host or contents changed, or
the assumptions no longer hold. Stop and reassess rather than loosening a gate.

The owner must explicitly choose `accept-one-attempt` for **each** of the
following keys in the signed `risk_acceptance` object. Omissions, new keys
and different values fail closed. This document records no personal decision.

| Key | Disposition and residual exposure |
|---|---|
| perl_file_path | File::Path 2.18 is present and affected by CVE-2026-139841/2/3/5. No Perl call or external pathname in the reviewed path. Non-root execution, private scratch, read-only mounts and Landlock reduce exposure. Startup and indirect calls remain uncertain. [Debian](https://security-tracker.debian.org/tracker/CVE-2026-139841) |
| sqlite_and_cpython | Module::Load and the SQLite shell were absent in inventory and CPU checks. Treat those matches as inapplicable for these exact bytes only. [SQLite FTS5](https://security-tracker.debian.org/tracker/CVE-2026-152923) remains present. No supplied SQL, databases, archives or remote inputs enter inference. Library use, CPython branch findings and transitive imports remain unresolved. |
| native_and_driver | The [heap](https://security-tracker.debian.org/tracker/CVE-2026-102010) and [aligned allocation](https://security-tracker.debian.org/tracker/CVE-2026-95619) findings cannot be excluded by small frames. Fixed artifacts, bounded inputs, process limits and isolation reduce exposure. Unassigned native files, Windows/WSL kernel and injected NVIDIA libraries remain trusted and incompletely scanned. |
| host_gpu_attestation | Require the signed single-device host observation and exact Docker UUID selection before start and load. The driver and daemon are trusted. There is no physical UUID attestation inside WSL. No index fallback. Require three active seccomp filters, AppArmor inactive and Landlock ABI 7. |
| static_ui_only | The [Vite advisory](https://github.com/advisories/GHSA-p4f5-76q4-ffq7) concerns a network-exposed development server. Use only the signed static build on the loopback HTTPS harness. No development server, proxy or remote client. |
| single_signer | One compromised owner key or mistaken decision removes the independent veto. Protect the private key, operator account and replay ledger. Do not use shared hosts, real customer inputs or public deployment. |

## Operator procedure

1. Review this policy commit and hosted CI. The owner exports a dedicated
   Ed25519 public key through a trusted channel, confirms the SHA-256 of
   its **raw 32 public bytes** and proves possession on a fresh, separate
   challenge. Use [the public key instructions](STAGE3E-APPROVAL.md#browser-only-handoff--illustrative-non-authorizing)
   for the owner only. Never disclose a private key or passphrase. With
   permission to publish that fingerprint, provision only `OWNER_SHA256`
   in local_mvp.py in a separate reviewed commit. Empty disables this mode.
   Verify the anchor-only diff and green hosted CI on the exact final SHA.
   Sign neither the unprovisioned policy nor a previous anchor commit.
2. Use the browser handoff steps 4–5 for a new guarded disposable cluster,
   protected persistent ledger, empty media directory, trusted loopback TLS,
   offline UI and live bindings. Never reset a ledger. Keep all grant files
   outside Git, model, UI and media. Use the browser field table with the
   following changes. Omit `independent_reviewer` entirely. Set `scope` to
   `local-mvp-disposable-https-v1`, `project_owner.identity` to the provisioned
   fingerprint and `project_owner.decision` to `accepted` only by owner choice.
   Include the six decisions above and `risk_review_sha256` from
   `local_mvp.risk_digest()` (UTF-8 with LF). Add `issued_at` in the same UTC
   seconds format as `expires_at`. Validity is at most 3600 seconds from issue,
   wall time 61–900 seconds including 60 seconds reserved for cleanup.
3. Scope is exactly one attempt, with both ordered cases
   `["one-english-square-draft","one-approved-source-square-video-10s-en-or-ar-EG"]`.
   Verify profile `b7bf508b9a07f130cb33705c03559faecd95443ee3a3e58f0eaa4daa32a7f9c1`,
   image, model manifest and wheel lock against the evidence. SD 1.5, FP16,
   512 square, 20 steps and mandatory checker are fixed by the profile.
   No reference upload. The only follow-up is a ten-second CPU video using
   the manually approved image, with separate manual video review.
4. Use a trusted clean checkout and the same Python environment as the
   browser runbook. Inspect the entire payload and confirm all live bindings.
   Generate the message with `python -B -m local_ai_linux.browser_run signing-bytes --local-mvp --payload PAYLOAD --out MESSAGE`.
   The domain is ASCII `marketpilot.browser.local-mvp.v1` followed by LF and
   canonical JSON. Sign the actual bytes as in step 6. The external envelope
   has only `payload` and `signatures`. Only `signatures.project_owner` is
   allowed, with raw `public_key` and `signature` in lowercase hex.
5. Use `python -B -m local_ai_linux.browser_run verify --local-mvp --review ENVELOPE`
   before and after staging the verified model. Never rely on the signing
   command alone. Only after both checks and genuine authorization use
   `python -B -m local_ai_linux.browser_run run --local-mvp --review ENVELOPE --model VERIFIED_MODEL`.
   Follow browser handoff step 8. Save the authenticated PNG and MP4 before
   the final decision closes the session. No automatic approval or replay.
   A failed launch consumes the attempt. Preserve uncertain holds and use
   the existing reconciliation procedure. Remove the anchor by reviewed
   commit after the demonstration. Never reuse the signed resources.
