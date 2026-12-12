# Standalone Linux image runtime

Stage 3C is a synthetic development tool for Docker Desktop with WSL2 or a
local Linux amd64 Docker engine. It has no HTTP listener, MarketPilot imports,
database connection, or worker integration. The application remains on the
Stage 2 provider and reservation path.

The launcher selects an immutable local image ID and talks to one fixed local
Docker endpoint with a fresh CLI config. The image starts a single non-root
Python process. Framed stdin and stdout carry an allowlisted subject, palette,
and 63-bit seed, followed by one 786,432-byte RGB frame and separate bounded
metrics. A handshake and isolation report precede loading. The Linux dialect
shares the Windows MPIB v1 request and image framing. Its `PROBE` has no body
and its `PROVED` carries three bytes for seccomp filter count, AppArmor status,
and Landlock ABI. The supervisor requires the Stage 3C image label. The benchmark keeps
only hashes and metrics and never saves images.

## Build and run the fake proof

Use PowerShell from the repository root. Existing Python 3.12 is sufficient.
BuildKit fetches the official Python base by distribution digest and five
Debian security artifacts by exact SHA-256 if they are uncached. Installation
of those artifacts and all runtime containers run without network access.

```powershell
$stage3cBase = 'docker.io/library/python@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217'
docker pull --platform linux/amd64 $stage3cBase
docker build --platform linux/amd64 --network none --pull=false --target fake -t marketpilot-stage3c-fake:local local_ai_linux
$stage3cFake = docker image inspect marketpilot-stage3c-fake:local --format '{{.Id}}'
python -B -m unittest discover -s local_ai_linux -p test_runtime.py
$env:MARKETPILOT_LINUX_FAKE_IMAGE = $stage3cFake
# Optional, requires an NVIDIA GPU but mounts no model and runs no inference.
$env:MARKETPILOT_LINUX_TEST_DEVICE = '1'
python -B -m unittest discover -s local_ai_linux -p test_runtime.py
Remove-Item Env:\MARKETPILOT_LINUX_FAKE_IMAGE
Remove-Item Env:\MARKETPILOT_LINUX_TEST_DEVICE
python -B local_ai_linux/supervisor.py fake $stage3cFake
python -B local_ai_linux/supervisor.py device-probe $stage3cFake
```

## Isolation and termination

The launcher requires cgroup v2, then checks Docker's effective container spec
before start. It requires UID/GID 65532, a read-only root, private PID, IPC, and
cgroup namespaces, `--network none`, `--cap-drop ALL`, no new privileges,
builtin seccomp, 16 MiB private `/dev/shm`, disabled logs and restart, zero core
dump limit, 256 file descriptors, and a 64 MiB per-file size limit. The fake
profile uses 256 MiB RAM, no additional swap, one CPU, 64 PIDs, and an 8 MiB
`noexec,nosuid,nodev` scratch tmpfs. The GPU profile uses 10 GiB RAM, no
additional swap, two CPUs, 128 PIDs, a 64 MiB scratch tmpfs, and device `0`
with NVIDIA compute/utility access. Its only application bind is a fresh,
hash-verified model copy, mounted read-only at `/model`.
`device-probe` tests those GPU restrictions with the fake image and no model.

The child independently checks its UID, capabilities, security flags, cgroup
and mount limits, absence of host mounts, scratch permissions, and that only
its isolated loopback interface exists. Before importing model libraries it
stacks a seccomp filter denying non-UNIX sockets, including IPv4 and IPv6
loopback, packet sockets and VSOCK. It requires `EPERM` in the negative tests.
AppArmor is required to enforce if the daemon reports it as active. The child
checks actual mount points and rejects unknown GPU driver or WSL mounts. On
WSL kernel `6.6.87.2-microsoft-standard-WSL2`, `CONFIG_SECURITY_APPARMOR=y`
was present but the booted module reported `enabled=N`. The runtime also
requires Landlock ABI 3 or later. It applies an allowlist for reads, limits
writes to scratch, shared memory and designated device nodes, and grants no
new execution rights. It verifies a readable container canary becomes
inaccessible after confinement. The ABI was 3 on Docker Desktop. These checks
require no Docker Desktop configuration change.

The GPU driver interface is shared with the host. Landlock ABI 3 does
not restrict GPU ioctls. NVIDIA device access and UNIX sockets still rely on
the WSL2 kernel, NVIDIA driver, container runtime, and private namespaces. The
cgroup memory limit covers host RAM. The normal PyTorch allocator cap is 4 GiB
and does not cap total NVIDIA VRAM.
[Landlock kernel documentation](https://docs.kernel.org/userspace-api/landlock.html)

The initial Landlock rule denied NVIDIA's open of
`/proc/self/task/<tid>/comm`, and `cuInit` returned 304. A syscall trace
confirmed the denied path. The GPU policy grants write and truncate to its
own process's `task` subtree to accommodate dynamically created threads.
Kernel checks still apply to each virtual file. It grants no create/remove
access there and continues to deny writes to `/proc/self/comm`,
`/proc/1/oom_score_adj`, and the rest of `/proc` outside that subtree. The
fake profile also denies thread metadata writes. The probes open those paths
to test permissions without writing new values.

On cancellation, timeout, crash, or OOM the supervisor disconnects locally,
confirms the stopped container and zero namespace PID with the original
daemon, then removes it by its immutable ID and checks it is gone. A fixed
GPU container name excludes concurrent launches through that daemon. An
exclusive local marker at `~/.marketpilot-stage3b/gpu.hold` also survives
supervisor process crashes. It records the daemon, container name and nonce.
Never clear a hold based only on an error or timeout. Check the recorded daemon
and nonce, reconcile the container and NVIDIA processes, and then clear the
marker only after a confirmed stop. If termination is uncertain the launcher
also retains any model staging copy. The marker uses file fsync. It is not a
power-loss durability guarantee on Windows or a multi-host reservation.

During verification, Docker timed out inspecting a completed GPU container
while BuildKit exported an image. The hold blocked later GPU attempts. The
container was reconciled against the original daemon and nonce, confirmed
exited with PID zero, and removed before the hold was cleared. Run timing and
hardware checks after image exports and advisory indexing have finished.

## GPU proof with a reviewed wheelhouse

Run the whole fake suite successfully first. Review the exact Linux wheel lock
and its SHA-256 independently before providing the approval digest. The lock is
for CPython 3.12, Linux amd64 and the CUDA 12.6 builds of PyTorch and TorchVision.
Fetch the exact artifacts listed in the lock from upstream into a fresh
disposable wheelhouse. Save the lock itself in that directory. Verify every
wheel's SHA-256 and review Python, CUDA/NVIDIA and base-image advisories. The
Docker build verifies the lock and actual wheel bytes again, installs offline
with `pip --no-deps --require-hashes` and runs `pip check`. It refuses a missing,
modified or unexpected bundle, or an approval digest mismatch. It does not use a Windows venv or the
backend venv for inference. [PyTorch CUDA index](https://download.pytorch.org/whl/cu126/torch/)
· [TorchVision CUDA index](https://download.pytorch.org/whl/cu126/torchvision/)

The exact CPython 3.12 Linux amd64 hashes were confirmed against the official
CUDA 12.6 index and the downloaded bytes.

| Wheel | SHA-256 |
| --- | --- |
| PyTorch `2.14.1+cu126` | `75727245346d8f92224a860bf40c56bd681edcfa0456d01d7dfcb0bf6f0cf86c` |
| TorchVision `0.29.1+cu126` | `f846900988cbd64b055886c9ad7e7a44606c5710e8272921062c647f237eae34` |

Review these CUDA builds through upstream advisories. The PyPI audit covers
the other 69 pins and does not establish advisory coverage for the CUDA wheels.

The upstream amd64 Python image had no newer patched manifest when checked.
The Dockerfile applies five Debian trixie-security packages. Their SHA-256
values came from APT indexes authenticated by the Debian archive keyring.
BuildKit verifies each digest before the offline package installation.

| Finding | Original package version | Disposition |
| --- | --- | --- |
| CVE-2026-107493 | OpenSSL `3.5.9-1~deb13u1` | Patched in `3.5.10-1~deb13u1`. The runtime accepts no certificate or PEM inputs. |
| CVE-2026-84786 | OpenSSL `3.5.9-1~deb13u1` | Patched in `3.5.10-1~deb13u1`. The runtime makes no TLS connections. |
| CVE-2026-107496 | OpenSSL `3.5.9-1~deb13u1` | Patched in `3.5.10-1~deb13u1`. The runtime accepts no CMS recipient certificates. |
| CVE-2026-136270 | glibc `2.41-12+deb13u5` | Patched in `2.41-12+deb13u6`. The runtime cannot gain privileges and accepts no caller environment. |
| CVE-2026-84243 | glibc `2.41-12+deb13u5` | Patched in `2.41-12+deb13u6`. The runtime accepts no caller locale or catalog files. |
| CVE-2026-148636 | Perl source `5.40.1-6+deb13u1` | Scout still reports this finding. The base ships `perl-base` and lacks the affected `CPAN::Meta::YAML` module, verified by an import probe. No exception rule was added. |

[OpenSSL advisories](https://openssl-library.org/news/vulnerabilities/)
· [Debian CVE-2026-148636](https://security-tracker.debian.org/tracker/CVE-2026-148636)

On a host permitted to fetch public package artifacts, the following prepares
the wheelhouse before any container runs. Supply the independently approved
digest first. The Windows development environment remains unchanged.

```powershell
$stage3cApproval = '<independently approved lowercase SHA-256 of the wheel lock>'
$stage3cLock = Get-Item -LiteralPath 'local_ai_linux/linux-amd64-cu126.lock.json'
if ((Get-FileHash -LiteralPath $stage3cLock.FullName).Hash.ToLowerInvariant() -cne $stage3cApproval) { throw 'Lock differs from approval' }
$stage3cWheels = Join-Path ([System.IO.Path]::GetTempPath()) ('marketpilot-stage3c-wheels-' + [guid]::NewGuid().ToString('N'))
New-Item -Type Directory -Path $stage3cWheels -ErrorAction Stop | Out-Null
$stage3cPins = Get-Content -LiteralPath $stage3cLock.FullName -Raw | ConvertFrom-Json
foreach ($stage3cPackage in $stage3cPins.packages.PSObject.Properties) {
    $stage3cWheel = $stage3cPackage.Value
    $stage3cTarget = Join-Path $stage3cWheels $stage3cWheel.wheel
    Invoke-WebRequest -Uri $stage3cWheel.url -OutFile $stage3cTarget -MaximumRedirection 0 -UseBasicParsing -ErrorAction Stop
    if ((Get-FileHash -LiteralPath $stage3cTarget).Hash.ToLowerInvariant() -cne $stage3cWheel.sha256) { throw 'Wheel hash differs' }
}
Copy-Item -LiteralPath $stage3cLock.FullName -Destination $stage3cWheels
```

Prepare one ordinary local directory containing exactly the 15 files and
subdirectories in `model_manifest.json`. Copy the previously verified files
from the local cache, leaving the cache alone. Never mount the cache itself.
Training checkpoints, symlinks, junctions and unknown artifacts are refused.
Inference uses local safetensors and no remote code. The built-in checker must
run once per frame and return an explicit safe result. An absent checker,
checker error, unsafe classification or malformed frame emits no image. The
checker has limited detection coverage. Review use restrictions, attribution
and redistribution conditions before reusing the model, and retain human
review of any future drafts. [Pinned model revision](https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5/commit/451f4fe16113bff5a5d2269ed5ad43b0592e9a14)
· [CreativeML OpenRAIL-M license](https://compvis-stable-diffusion-license.static.hf.space/index.html)

```powershell
$stage3cWheels = '<absolute path to the reviewed wheelhouse>'
$stage3cModel = '<absolute path to the reviewed 15-file model copy>'
$stage3cApproval = '<independently approved lowercase SHA-256 of the wheel lock>'
docker build --platform linux/amd64 --network none --pull=false --target gpu `
  --build-context "wheelhouse=$stage3cWheels" --build-arg "APPROVED_LOCK_SHA256=$stage3cApproval" `
  -t marketpilot-stage3c-gpu:local local_ai_linux
$stage3cGpu = docker image inspect marketpilot-stage3c-gpu:local --format '{{.Id}}'
python -B local_ai_linux/supervisor.py gpu $stage3cGpu --model $stage3cModel `
  --approved-lock-sha256 $stage3cApproval --gpu-proof
```

Build the separate proof target to exercise checker and allocator faults. The
normal image lacks the fault module and rejects the proof role. The proof
image cannot run the normal benchmark. The allocator proof caps one CUDA
allocator at 64 MiB and makes one 96 MiB allocation request with no tensor
fill or stress loop. It checks for `torch.OutOfMemoryError`, zero allocated and
reserved bytes, a terminal error, and a fresh successful frame. Host
`nvidia-smi` samples device-wide memory before, during and after the test.
Samples include other desktop activity.

The positive checker proof injects a known model concept vector at the visual
projection output. The real checker computes similarity and rejects the
synthetic frame. This tests the decision and output gate without generating
harmful imagery or measuring classifier accuracy. The missing and exception
proofs remove a loaded checker reference or trigger a checker-stage fault. The
supervisor accepts only the terminal error and verifies exit, EOF and container
removal. The live cancellation test verifies recovery in a fresh instance.

```powershell
docker build --platform linux/amd64 --network none --pull=false --target gpu-proof `
  --build-context "wheelhouse=$stage3cWheels" --build-arg "APPROVED_LOCK_SHA256=$stage3cApproval" `
  -t marketpilot-stage3c-proof:local local_ai_linux
$env:MARKETPILOT_LINUX_GPU_IMAGE = $stage3cGpu
$env:MARKETPILOT_LINUX_GPU_PROOF_IMAGE = docker image inspect marketpilot-stage3c-proof:local --format '{{.Id}}'
$env:MARKETPILOT_LINUX_GPU_MODEL = $stage3cModel
$env:MARKETPILOT_LINUX_GPU_APPROVAL = $stage3cApproval
python -B -m unittest discover -s local_ai_linux -p test_runtime.py -k RealGpuRuntimeTests
Remove-Item Env:\MARKETPILOT_LINUX_GPU_IMAGE,Env:\MARKETPILOT_LINUX_GPU_PROOF_IMAGE,Env:\MARKETPILOT_LINUX_GPU_MODEL,Env:\MARKETPILOT_LINUX_GPU_APPROVAL

docker scout sbom --format spdx local://marketpilot-stage3c-gpu:local
docker scout cves --only-severity critical,high local://marketpilot-stage3c-gpu:local
```

If full-layer indexing times out, collect a package-metadata SBOM from the
exact final image and pass it to Scout. The inventory covers Debian and
Python packages with installed metadata. A full-layer scan can also detect
standalone binaries or runtime libraries with no package metadata. Scout
exit code 2 indicates a recorded high or critical finding.

```powershell
python -B local_ai_linux/audit_inventory.py $stage3cGpu
```

On the verification host, Docker Scout's full-layer index of the rebuilt
image timed out. The SPDX 2.3 installed-package audit of
`sha256:0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0`
contained 200 entries, including 87 Debian binary packages, their source
identities, and 72 Python packages including the base image's pip. Scout
reported only `CVE-2026-148636`; the affected module import failed in this
exact image. The separate Python advisory scan covered the 69 locked PyPI
wheels and found no advisories. CUDA wheel hashes were verified separately
against the upstream index.

The GPU command first tests the GPU container boundary without mounting the
model. The benchmark then uses 20 fixed synthetic requests at 512×512, FP16,
and 20 steps. It records sandbox startup and model loading separately from
per-frame duration, allocator peaks and sampled total device memory. Before
integration, require the live checker evidence, GPU-specific cancellation and
memory recovery on the target driver, and an independent review of the device
boundary and supply chain. There is no application setting in this stage that
enables real GPU inference.

## Stage 2 contract and remaining integration work

The visual enum mappings, `visual-v1` prompt text, unsigned 63-bit seed and
786,432-byte RGB frame match `backend/app/creative_background.py`. The Stage 2
fake subprocess uses a nine-byte palette-and-seed request and an eight-second
deadline. Stage 3C uses MPIB framing, multi-operation startup, and a bounded
180-second offline cold load. Its local hold is independent of the PostgreSQL
reservation and worker fence. A future adapter needs a new immutable provider
profile and must honor the remaining lease and authorization before publication.
`RuntimeCanceled`, `TimeoutError`, and a terminal `Rejected` are reported only
to the caller after the context has verified stop. `UncertainStop` overrides a
pending outcome if that verification fails and must keep the database slot.
The current 60-second lease cannot contain either the measured 106.26-second
Stage 3B load or the 60.63-second Stage 3C load. Benchmark cold preparation
separately from an admitted job and re-evaluate lifecycle design before
integration.

## Stage 3B benchmark baseline on the RTX 3060 Laptop GPU

Docker Desktop with WSL2 and driver 610.60 completed 20 isolated synthetic
generations. Sandbox startup was 0.64 s and offline verification/model load
took 106.26 s. Per-frame p50 was 3.84 s and p95 was 4.06 s. Peak allocated,
reserved and sampled device-wide memory were 2.32, 2.56 and 3.60 GiB.
Three seccomp filters were active. AppArmor was unavailable on this engine.

The live checker ran once for every returned frame. Missing, failed and
rejected checker outcomes were covered by deterministic tests. The real
cancellation test removed the stopped GPU container and a fresh instance
returned a frame. The Linux cgroup OOM test used the fake image. A real CUDA
allocator OOM and a live positive classifier decision were open at this baseline.

## Stage 3C hardware verification

The rebuilt normal image generated all 20 frames. Its batch digest matched
the Stage 3B result. The sandbox started in 1.42 s, model verification and load
took 60.63 s, warm p50 was 3.98 s and p95 was 4.16 s. Peak allocated, reserved,
and sampled device-wide memory were 2.32, 2.56 and 3.60 GiB. The measurements
are one run from the verified local model copy with Landlock ABI 3, three
seccomp filters and AppArmor inactive.

The instrumented positive decision, missing checker and checker exception
each returned only a terminal error. The allocator proof produced a real
CUDA allocator OOM without allocating or reserving the requested tensor.
Device-wide usage was 783 MiB before the proof, 892 MiB with the CUDA context
ready, and 783 MiB after verified removal. A fresh container generated a
frame. The cancellation regression also returned a fresh frame after
confirmed termination, and the second Docker client was refused while the
first owned the GPU container slot.
# Stage 3D worker integration

`worker_adapter.py` runs on the trusted worker host. Only the integration test
runner injects it into creative admission and processing. There is no browser
choice, runtime setting, or application route for the container provider. The
existing Pillow and Stage 2 fake profiles keep their identities. Fixture-backed
images and videos continue through their existing renderers.

The injected worker accepts only a fixed fake image ID and synthetic business.
PostgreSQL must be loopback `marketpilot_integration_test` in a randomized
`marketpilot_it_…` schema. To exercise the complete lifecycle, first use the
disposable PostgreSQL instructions in the root `README.md` and the
repository's PostgreSQL test fixture configuration. Use a separate PostgreSQL
16 container on a random loopback port with its data directory on tmpfs.
Resolve the local, reviewed fake image to its full `sha256:` image ID and use
that value in the test environment. No CUDA or model files are needed.

```powershell
$env:PYTHONPATH = (Get-Location).Path
$env:MARKETPILOT_STAGE3D_TEST_FAKE_IMAGE = '<reviewed fake image ID>'
Push-Location backend
try {
    .\.venv\Scripts\python.exe -m pytest -q --postgres-integration tests/test_creative.py -k 'container or real_profile'
} finally {
    Pop-Location
}
```

A creative reservation binds the immutable profile digest. Revision
`8ea51c427b39` adds one journal entry per started container reservation, with
the original fence, nonce, deadline, daemon ID and immutable container ID.
The reservation and journal survive campaign deletion. The worker commits the
creation intent before calling Docker and the returned ID before authorizing
start. The job's cancel marker is durable independently of the journal. The
worker rechecks the session, membership, role, campaign and fence at launch and
publication and renews the 60-second lease no more than once per five seconds,
up to a hard 270-second attempt deadline. It does not renew sessions. Write
transactions acquire user/session, membership, campaign, job and journal locks
in that order. No database transaction spans the container calls.

```text
queued -> claimed -> reserved -> creating -> created -> running
                                                          |
                                            valid frame + STOP or abort
                                                          v
                                   stopped <- verified reap <- stopping
                                      |
                   release on final transaction or explicit recovery
```

Docker receives a fixed synthetic mode, preverified image, and per-run nonce.
The MPIB payload contains an enum subject, enum palette and internal seed. The
runtime returns one RGB frame, then must acknowledge STOP, exit successfully,
and close stdout. The host composes campaign copy only after that exchange and
cleanup. No model, media, database, Docker socket, host environment or session
data is mounted or passed to the fake container. Treat the local Docker engine
and the host-side supervisor as privileged. Never expose the daemon to FastAPI
or mount its socket in a runtime container.

Timeout, worker disappearance and daemon loss do not clear a reservation.
An internal integration runner can call `recover_container` once a worker is
gone or the lease has expired. It requires the recorded daemon, container ID,
image, name and nonce before terminating and removing the exact container. A
persisted stop proof can be finalized after a worker restart. An unresolved
creation intent, an unavailable engine, a missing container before proof, or
an identity mismatch leaves the slot held. Disabling or removing test wiring
does not release slots. Preserve the journal and reservations in backups. Stop
workers before applying the migration or rolling back application code. The
schema migration is forward-only.

The real-profile format binds the image ID, verified model revision and
manifest hash, wheel-lock hash, protocol, sandbox version, prompt/compositor
versions, and fixed inference parameters. The Stage 3C candidate is pinned in
`backend/app/creative_container_profile.py`. It requires independent approval
of the exact canonical profile digest in addition to the offline bundle checks.
Stage 3E adds a separate opt-in test adapter gated by a disposable PostgreSQL
cluster and an externally authenticated review record. See the
[Stage 3E approval package](STAGE3E-APPROVAL.md). Stage 3C's
full-layer vulnerability scan remains incomplete. GPU driver and device access
remain a separate attack surface even with network, filesystem and process
isolation. Synthetic lifecycle evidence does not qualify a real GPU rollout.
