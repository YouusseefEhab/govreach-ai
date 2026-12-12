# Stage 3E independent security approval package

**BLOCKED — INDEPENDENT SECURITY APPROVAL REQUIRED.** This package describes
the candidate and the proposed bounded test. The reviewer must supply their
own approval record. The current application and demo have no real GPU route.

## Immutable candidate

| Artifact or contract | Exact identity |
| --- | --- |
| Canonical container profile | `efc5880650d23e375943bbe856fbe751915e36a3a39ed68b6d7e7f600cd7fa5e` |
| GPU image ID | `sha256:0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0` |
| Stable Diffusion 1.5 revision | `451f4fe16113bff5a5d2269ed5ad43b0592e9a14` |
| `model_manifest.json` SHA-256 | `999f1489ec3e42ce17d4217161b2dbf9f26c7169b632a7470cfdff0858a98038` |
| `linux-amd64-cu126.lock.json` SHA-256 | `5d71b9f803d7b922147c35c635d3d6c801d472e52595a8bd7953ab2f1dcbdbf8` |
| Protocol, visual prompt, compositor | `MPIB-v1-stage3c`, `visual-v1`, `pillow-v1` |
| Inference | One 512×512 RGB frame, 20 steps, FP16, guidance 7.5, required safety checker |
| Seed | Low 63 bits from SHA-256 over the job UUID and immutable profile digest |

The model manifest enumerates 15 files with individual SHA-256 values. The
wheel lock lists artifact names, origins, versions and SHA-256 values. Review
both directly and verify the offline source bundle. The harness verifies the
manifest, lock, source model and its disposable copy before a launch. The
pinned image was built offline and advertises the matching lock and
`stage3c-landlock` boundary. The model license is CreativeML OpenRAIL-M. Keep
its use restrictions, attribution and redistribution terms in scope.

## Sandbox and supply chain evidence

- The checked configuration is Linux AMD64, non-root UID/GID 65532, read-only
  root and model mount, `--network=none`, private IPC and cgroup namespaces,
  builtin seccomp, no new privileges, and all capabilities removed. The only
  GPU request is device 0. Docker uses a fixed local endpoint and an empty
  client configuration. The container receives no Docker socket, PostgreSQL
  URL, campaign copy or private asset paths. The wire data is an enumerated
  subject, palette and server-derived seed.
- The Stage 3C run reported Landlock ABI 3 and three active seccomp filters.
  AppArmor was inactive on that engine. It tested the boundary before loading
  weights. The exact image was exercised on Windows 11 Docker Desktop WSL2,
  an RTX 3060 Laptop GPU with 6 GiB VRAM, and NVIDIA driver 610.60. This is
  historical standalone evidence. Stage 3E must capture its own live proof.
- NVIDIA device IOCTLs and the WSL2/NVIDIA driver remain a shared host attack
  surface. Landlock and network isolation do not mediate that device interface.
  Treat the Docker daemon and worker host as privileged. Do not use the GPU
  test profile on a production or multi-tenant host.
- The previous installed-package SBOM for the exact image contained 200
  entries. Scout reported `CVE-2026-148636` against the Perl source package.
  The affected `CPAN::Meta::YAML` module was absent in that indexed image.
  Keep the finding in the record until the reviewer accepts that disposition.
  The previous PyPI audit reported no advisories for 69 locked wheels. CUDA
  wheel provenance and hashes were checked separately. Image contents outside
  package metadata still require a completed full-layer audit.
- The pinned runtime requires its expected safety checker and verifies each
  frame's checker decision before emitting RGB. The Stage 3C proof image
  exercised checker rejection, absence, exception and allocator OOM with a
  terminal error and no image. The Stage 3E adapter discards any attempt that
  does not yield one valid frame, STOP acknowledgment, clean exit and exact
  container removal. A checker success is not a content safety guarantee.

## Proposed execution scope and recovery

Authorize only `stage3e-disposable-synthetic-only`. The opt-in suite contains
one attempt intended to seal and review a synthetic draft and one request
intended to cancel after INFER dispatch. Each uses a disposable PostgreSQL 16
cluster at revision `8ea51c427b39`, a randomized `marketpilot_it_…` schema and a
temporary private media root. No changes to existing databases or media are
in scope. Browser and API callers cannot select the GPU provider.

The host adapter first checks the PostgreSQL container's immutable ID,
synthetic name and label, pinned image, tmpfs data directory and random
loopback port. The application verifies the PostgreSQL system ID, database
name, schema and connection port before admission, claiming or publication.
It uses the Stage 3D journal and global reservation index. The same host marker
and fixed container name used by Stage 3C also serialize access across
clusters and separate Docker clients.

The worker renews its 60-second lease with current authorization through a
270-second absolute deadline. The LOAD IPC operation is limited to 180 seconds,
INFER to 35 seconds and STOP to 5 seconds. The GPU container has limits of
10 GiB RAM, two CPUs, 128 processes, 64 MiB scratch, and 16 MiB shared memory.
The prior proof used the runtime's CUDA allocator guard and bounded GPU memory
sampling. Record the live lease progression, load and inference times, and
allocator and device measurements. Use host GPU activity evidence if claiming
cancellation during CUDA execution. An INFER write proves IPC dispatch only.

On failure or user cancellation, stop the attached CLI and verify the exact
container's daemon, immutable ID, image, name and nonce. Require an exited
container with PID zero, remove it without force, and confirm absence. A
crash, lost response or ambiguous termination keeps the PostgreSQL reservation
and the host device hold. Reconciliation requires the recorded identity and
fresh proof before either can be cleared. An unresolved create without an ID
requires separate operator investigation. Do not delete an unknown marker,
mount or container. If a test is ambiguous, preserve its isolated database and
model staging until reconciliation rather than discarding the evidence.

No daemon shutdown or restart is authorized by this scope. Test that separately
only on a genuinely disposable engine with explicit permission. This approval
scope cannot enable real GPU routing in the synthetic demo.

## Stage 3E evidence available for review

- The cached image ID and its boundary, profile and lock labels matched. The
  checked-in manifest and wheel-lock hashes matched. The pinned model snapshot
  was absent from the standard offline cache. A similarly named cache included
  a path resolving outside the expected cache and was refused. The complete
  staged model still needs verification before any hardware test.
- The Stage 3E full-layer Scout scan hit a Windows temporary-file error. A
  clean-cache retry reached its 120-second limit without producing a verdict.
  The historic package inventory remains partial evidence. There is no
  completed full-layer finding set for this image.
- The disposable PostgreSQL identity preflight verified the container and its
  PostgreSQL system ID without starting an inference container. Simulated GPU
  tests covered immutable retries, checker rejection, a stale publication
  fence and preservation of the device hold without exact exit evidence.
- The regression runs passed 644 SQLite tests, 129 isolated PostgreSQL tests,
  23 HTTPS Chrome scenarios, and 20 standalone protocol and fake-container
  checks. The two Stage 3E hardware cases were skipped. Prior Stage 3C GPU
  evidence remains distinct from these results. No Stage 3E GPU timing, live
  checker or daemon-loss evidence was collected.

## Reviewer record

These fields are for an independent reviewer. Leave the record absent until
the reviewer has examined the exact candidate and accepted the bounded scope.
The operator must authenticate the record against the review system before use.
The harness validates its content and digest. It has no reviewer trust store or
signature-verification service.

| External JSON field | Required value |
| --- | --- |
| `reviewer` | Independent reviewer's identity |
| `decision` | Reviewer's decision. The harness accepts only `approved` |
| `approved_on` | Reviewer's ISO date, `YYYY-MM-DD` |
| `scope` | `stage3e-disposable-synthetic-only` |
| `profile_digest` | The exact canonical profile reviewed above |
| `evidence_ref` | Review record or decision reference that the operator can authenticate |

After independent approval, use an ordinary offline model directory containing
exactly the manifest files. Prepare a dedicated PostgreSQL container named
`marketpilot-stage3e-pg-` followed by a fresh 32-character hex UUID and set
label `org.marketpilot.stage3e.postgres` to that name. Use the exact PostgreSQL
image in `gpu_worker_adapter.py`, `--rm`, `--publish 127.0.0.1::5432`, and
`--tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,size=256m`. Use only synthetic
database credentials and the standard `MARKETPILOT_TEST_DATABASE_URL` with the
new assigned port. From `backend/`, the reviewed operator can set the following
process-local values and run the two cases. The normal CI and test commands
leave them unset.

```powershell
$env:MARKETPILOT_STAGE3E_REVIEW = '<absolute path to independently supplied record>'
$env:MARKETPILOT_STAGE3E_MODEL = '<absolute path to verified offline model directory>'
$env:MARKETPILOT_STAGE3E_POSTGRES_ID = '<full ID of the disposable PostgreSQL container>'
$env:MARKETPILOT_STAGE3E_RUN = '1'
try {
    .\.venv\Scripts\python.exe -B -m pytest -q -s --postgres-integration tests/test_creative_gpu.py -k disposable_hardware
} finally {
    'RUN','REVIEW','MODEL','POSTGRES_ID' | ForEach-Object {
        Remove-Item -LiteralPath "Env:MARKETPILOT_STAGE3E_$_" -ErrorAction SilentlyContinue
    }
}
```
