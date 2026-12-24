# Private local MVP browser authorization

This is an optional policy for one synthetic demonstration on the reviewed
Windows laptop. Independent assessments remain advisory evidence in this mode.
The normal browser policy still requires two signatures. Backend-only grants
are separate. Normal application servers have no GPU route.

**Product photo candidate on hold.** The prior 20-step image and its grants
cannot authorize this build. Review the [candidate evidence](STAGE3E-APPROVAL.md)
and obtain a clean hosted run before preparing a new single-use grant. The
Qwen commit's dependency audit failed for Pillow 13.0.0
([ImageMath advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)).
A pinned backport addresses the native arithmetic error in the specific
reviewed wheels. The unpatched base remains flagged. Require matching binary
hashes, passing regressions and the dependency gate before signing.
Keep the real launch disabled while any required check is unresolved.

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
3. For the product photograph use exactly one attempt with ordered cases
   `["one-english-square-draft","one-signed-photo-optional-approved-cpu-branding-v1"]`.
   Verify profile `0a708767a9df7e8f17bd8c3cf9928865b5cbb2a7a1c2927664ae75f06ed98e79`,
   image, model manifest and wheel lock against the evidence. SD 1.5, FP16,
   512 square, batch one, 28 steps, guidance 7.5 and mandatory checker are
   fixed by the profile. From backend run
   `python -B -m scripts.prepare_product_photo` for the first proposal.
   Qwen is constrained to the owner's exact wording for this first example.
   For a different synthetic brief, pass `--stdin` with one JSON object
   containing business, product, objective and style. Review the returned
   English direction and negative prompt in `backend/app/product_photos.py`.
   Add exactly the returned object under the signed payload's `photo`
   field (keys `offer` and `direction`). Reject unsafe, unfaithful or
   sensitive proposals. The proposal itself grants no authority. Use a
   fresh root, IDs and nonce. No reference upload or video.
   The separate video scope cannot be combined with CPU branding.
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
   In the private browser use the seeded plan, English, square, no reference.
   Submit one image. Inspect the authenticated raw PNG and check its hash
   against private `raw-photo.json`. Reject if the subject, photographic
   quality or safety is unsatisfactory. Only after manual approval submit
   one more square image on that same plan for CPU-only composition.
   Check `branded-photo.json`, save both private PNGs before the final
   decision closes the session, and review the branded draft separately.
   Never copy private evidence into Git. No automatic approval or replay.
   A failed launch consumes the attempt. Preserve uncertain holds and use
   the existing reconciliation procedure. Remove the anchor by reviewed
   commit after the demonstration. Never reuse the signed resources.
