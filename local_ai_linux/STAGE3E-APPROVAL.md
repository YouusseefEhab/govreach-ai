# Stage 3E independent security approval package

**BLOCKED — INDEPENDENT SECURITY APPROVAL REQUIRED.** This package describes
the candidate and the proposed bounded test. The reviewer must supply their
own approval record. The current application and demo have no real GPU route.

## Immutable candidate

| Artifact or contract | Exact identity |
| --- | --- |
| Canonical container profile | `efc5880650d23e375943bbe856fbe751915e36a3a39ed68b6d7e7f600cd7fa5e` |
| GPU image ID / OCI index | `sha256:0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0` |
| Linux AMD64 image manifest | `sha256:712adfbf1526bcc0e63656d9955ab719e009bd909fdc6dfb0f541706a7324251` |
| Linux AMD64 image config | `sha256:fc911e3b5ec4e5519be0b8830e041e1385ad4f1c97e0458927ee567294f9e43d` |
| Stable Diffusion 1.5 revision | `451f4fe16113bff5a5d2269ed5ad43b0592e9a14` |
| `model_manifest.json` SHA-256 | `999f1489ec3e42ce17d4217161b2dbf9f26c7169b632a7470cfdff0858a98038` |
| `linux-amd64-cu126.lock.json` SHA-256 | `5d71b9f803d7b922147c35c635d3d6c801d472e52595a8bd7953ab2f1dcbdbf8` |
| Protocol, visual prompt, compositor | `MPIB-v1-stage3c`, `visual-v1`, `pillow-v1` |
| Inference | One 512×512 RGB frame, 20 steps, FP16, guidance 7.5, required safety checker |
| Seed | Low 63 bits from SHA-256 over the job UUID and immutable profile digest |

The candidate profile digest was recomputed from the committed profile. The
manifest and wheel-lock bytes matched their pins. The pinned image is Linux
AMD64 and advertises the same wheel-lock digest, `gpu` profile and
`stage3c-landlock` boundary. The saved OCI index, selected platform manifest,
image config and all ten Linux AMD64 layer blobs matched their SHA-256
descriptors. The model manifest and wheel lock embedded in those layers also
matched the committed pins. The wheel lock lists artifact names, origins,
versions and hashes. Its previous build-time audit remains the evidence for
the original wheel archives. [Model manifest](model_manifest.json) · [Wheel lock](linux-amd64-cu126.lock.json)

From the repository root, recompute the candidate digest and artifact hashes
without loading application settings or starting the worker.

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath 'local_ai_linux/model_manifest.json','local_ai_linux/linux-amd64-cu126.lock.json'
Push-Location backend
try {
    .\.venv\Scripts\python.exe -B -c 'from app.creative_container_profile import REAL_CONTAINER_CANDIDATE as p; print(p.digest, p.real_routing_enabled)'
} finally {
    Pop-Location
}
```

## Offline model path and validation

The standard cache under `models--stable-diffusion-v1-5--stable-diffusion-v1-5`
has no snapshot for the pinned revision. The historical
`models--runwayml--stable-diffusion-v1-5` cache contains that exact revision.
Four weight links resolve into the shared Hugging Face `hub/blobs` store. The
other links resolve into the legacy repository's own `blobs` directory. This
accounts for the earlier repository-local path rejection.

All **15 files and 5,482,652,200 bytes** matched the SHA-256 hashes in the
manifest. An ordinary link-free copy passed the existing `verify_model`
validator for exact file set, digest and checker declaration. The model index
declares `StableDiffusionPipeline` and `StableDiffusionSafetyChecker`. The cache
remains a source for staging. The worker requires the verified ordinary copy
and revalidates it before mounting it read-only. The CreativeML OpenRAIL-M
license's use, attribution and redistribution conditions still apply.

From the repository root, run the first command to verify source bytes only.
The second also stages a fresh copy under the local temporary directory and
reports its path. Neither command starts Docker or a model process. Missing
caches or snapshots return `unavailable` with exit 2. A present snapshot with
bad links, missing artifacts, or a digest mismatch returns `untrusted` with
exit 3. Read or staging I/O failures return exit 4.

```powershell
.\backend\.venv\Scripts\python.exe -B local_ai_linux\stage_review_model.py
.\backend\.venv\Scripts\python.exe -B local_ai_linux\stage_review_model.py --stage
```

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
  The Landlock ruleset requires ABI 3 for filesystem mediation, including
  truncation. Network isolation comes from the Docker network namespace and
  the runtime's seccomp policy. [Linux Landlock documentation](https://docs.kernel.org/userspace-api/landlock.html)
- NVIDIA device IOCTLs and the WSL2/NVIDIA driver remain a shared host attack
  surface. Landlock and network isolation do not mediate that device interface.
  Treat the Docker daemon and worker host as privileged. Do not use the GPU
  test profile on a production or multi-tenant host. Host inspection in this
  review confirmed driver `610.60` and 6,144 MiB VRAM. The image scan cannot
  assess host driver or WSL kernel vulnerabilities. [NVIDIA CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
- The previous installed-package SBOM for the exact image contained 200
  entries. Scout reported `CVE-2026-148636` against the Perl source package.
  This review inspected the ten verified layers without starting the image.
  The dpkg status recorded 87 installed packages, including `perl-base`
  `5.40.1-6+deb13u1` from the `perl` source. No layer contained a path ending
  in `CPAN/Meta/YAML.pm`. The layer inventory counted 71 dependency metadata
  paths under `/opt/dependencies`. This supports the prior module-absence
  observation. Keep the finding in the record pending independent disposition.
  The previous PyPI audit reported no advisories for 69 locked wheels. CUDA
  wheel provenance and hashes were checked separately. Debian still lists the
  trixie Perl source as affected. Treat the previously observed module absence
  as an applicability observation pending independent disposition.
  [Debian tracker for CVE-2026-148636](https://security-tracker.debian.org/tracker/CVE-2026-148636)
- The pinned runtime requires its expected safety checker and verifies each
  frame's checker decision before emitting RGB. The Stage 3C proof image
  exercised checker rejection, absence, exception and allocator OOM with a
  terminal error and no image. The Stage 3E adapter discards any attempt that
  does not yield one valid frame, STOP acknowledgment, clean exit and exact
  container removal. This review matched the embedded model manifest hash and
  confirmed the checker requirement in the archived runtime source. A checker
  success is not a content safety guarantee.

## Image vulnerability scan

Docker Scout `1.24.0` read the verified `linux/amd64` archive and stored it for
indexing. The scan reached the 240-second limit at `Indexing` and produced no
SARIF report. The saved archive was 3,794,046,976 bytes. Earlier Scout attempts
through the local image store failed to open a Windows temporary file or timed
out. None of those attempts establishes a complete vulnerability finding set.

Grype `0.122.1` was also run against the same local OCI archive with
`--platform linux/amd64 --scope all-layers`. The official Windows AMD64 release
archive matched its published SHA-256
`24e19d6378782d2da343b80c632e342bcdd3bd1bf44e415a0ff81cf85ce1043a`.
Grype stopped during cataloging with a 2 GiB decompression guard on layer
`sha256:80fe2a2665e65144c233ca2e6bcdfa1a7b90e13516f3a9beb0f6809507b2604d`.
It produced no finding set. [Grype release](https://github.com/anchore/grype/releases/tag/v0.122.1) · [Grype archive scan reference](https://oss.anchore.com/docs/reference/grype/cli/)

The prior Debian and installed Python metadata scan is the available
advisory evidence. It cannot establish coverage of standalone binaries,
unregistered native libraries, or everything in the OCI layers. Neither
image scanner covers the mounted model files, injected WSL/NVIDIA driver
files, Windows host driver, or WSL kernel. The independent reviewer still
needs to resolve the full-image coverage gap and the driver exposure before
approving a hardware run.

For the archive scan, use a new scratch directory outside the repository. The
local image ID is the OCI index digest. The archive's selected platform
manifest, config, and layer digests bind the bytes examined by the scanner.
These commands read the image and never start a container.

```powershell
$image = 'sha256:0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0'
$engine = 'npipe:////./pipe/dockerDesktopLinuxEngine'
docker --host $engine image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}} {{json .Config.Labels}}' $image
docker --host $engine image save --output candidate.tar $image
tar -xOf candidate.tar index.json
docker scout cves --platform linux/amd64 --exit-code --format sarif --output findings.sarif archive://candidate.tar
```

Scout exit 2 indicates findings. A scan failure or timeout does not constitute
a finding set. [Docker Scout archive scan reference](https://docs.docker.com/reference/cli/docker/scout/cves/)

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

- The disposable PostgreSQL identity preflight verified the container and its
  PostgreSQL system ID without starting an inference container. Simulated GPU
  tests covered immutable retries, checker rejection, a stale publication
  fence and preservation of the device hold without exact exit evidence.
- The regression runs passed 644 SQLite tests, 129 isolated PostgreSQL tests,
  23 HTTPS Chrome scenarios, and 20 standalone protocol and fake-container
  checks. The two Stage 3E hardware cases were skipped. Prior Stage 3C GPU
  evidence remains distinct from these results. No Stage 3E GPU timing, live
  checker or daemon-loss evidence was collected.
- This review confirmed the committed `64bc877` baseline, Alembic head
  `8ea51c427b39`, and the successful baseline CI run. The rerun passed 22 static
  and fake-container checks with five GPU checks skipped. The isolated SQLite
  approval-gate suite passed nine tests and skipped two GPU cases. The first
  run overlapped with archive work and could not confirm removal of one exited
  fake container after `docker info` failed. The separate rerun passed, and
  the exited fake container was verified by full ID and nonce and removed.
  No GPU test was executed during this review. [Baseline CI](https://github.com/YouusseefEhab/govreach-ai/actions/runs/49019123402)

## Reviewer record

These fields are for an independent reviewer. Leave the record absent until
the reviewer has examined the exact candidate and accepted the bounded scope.
The operator must authenticate the record against the review system before use.
The harness validates its content and digest. It has no reviewer trust store or
signature-verification service.

| Independent reviewer entry | Recorded value |
| --- | --- |
| Reviewer identity | |
| Approval decision | |
| Approval date | |
| Signature | |
| Authorized scope | |
| Authenticated decision reference | |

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
