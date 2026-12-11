# Standalone Linux image runtime

Stage 3B is a synthetic development tool for Docker Desktop with WSL2 or a
local Linux amd64 Docker engine. It has no HTTP listener, MarketPilot imports,
database connection, or worker integration. The application remains on the
Stage 2 provider and reservation path.

The launcher selects an immutable local image ID and talks to one fixed local
Docker endpoint with a fresh CLI config. The image starts a single non-root
Python process. Framed stdin and stdout carry an allowlisted subject, palette,
and 63-bit seed, followed by one 786,432-byte RGB frame and separate bounded
metrics. A handshake and isolation report precede loading. The Linux dialect
shares the Windows MPIB v1 request and image framing. Its `PROBE` has no body
and its `PROVED` carries seccomp and AppArmor evidence. The benchmark keeps
only hashes and metrics and never saves images.

## Build and run the fake proof

Use PowerShell from the repository root. Existing Python 3.12 is sufficient.
The only fetch in this section is the official base image by distribution
digest. BuildKit can look up that digest when resolving the base. Build steps
and runtime containers run without network access.

```powershell
$stage3bBase = 'docker.io/library/python@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217'
docker pull --platform linux/amd64 $stage3bBase
docker build --platform linux/amd64 --network none --pull=false --target fake -t marketpilot-stage3b-fake:local local_ai_linux
$stage3bFake = docker image inspect marketpilot-stage3b-fake:local --format '{{.Id}}'
python -B -m unittest discover -s local_ai_linux -p test_runtime.py
$env:MARKETPILOT_LINUX_FAKE_IMAGE = $stage3bFake
# Optional, requires an NVIDIA GPU but mounts no model and runs no inference.
$env:MARKETPILOT_LINUX_TEST_DEVICE = '1'
python -B -m unittest discover -s local_ai_linux -p test_runtime.py
Remove-Item Env:\MARKETPILOT_LINUX_FAKE_IMAGE
Remove-Item Env:\MARKETPILOT_LINUX_TEST_DEVICE
python -B local_ai_linux/supervisor.py fake $stage3bFake
python -B local_ai_linux/supervisor.py device-probe $stage3bFake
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
checks actual mount points and rejects unknown GPU driver or WSL mounts. Docker
Desktop may run without AppArmor, which the report shows explicitly. GPU
device access and UNIX sockets still rely on the WSL2 kernel, NVIDIA driver,
container runtime and private namespaces. The cgroup memory limit covers host
RAM. The PyTorch allocator cap is 4 GiB and does not cap total NVIDIA VRAM.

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

The initial audit found no published advisories for the 69 PyPI pins. The
CUDA wheels use the official PyTorch index and require separate advisory
coverage. Docker Scout reported six high findings in the pinned base across
OpenSSL, glibc and Perl. The synthetic runtime accepts no attacker-controlled
certificates, locale/environment values, or Perl metadata, and runs with no
network or new privileges. Keep this base scoped to the standalone proof and
review a patched replacement before integration.

| Base package | High findings | Next review |
| --- | --- | --- |
| OpenSSL | CVE-2026-107493, CVE-2026-84786, CVE-2026-107496 | Debian fix `3.5.10-1~deb13u1` |
| glibc | CVE-2026-136270, CVE-2026-84243 | Debian fix `2.41-12+deb13u6` |
| Perl | CVE-2026-148636 | Scout reported no Debian fix for this package. Review a base without the affected component or a later patched release. |

[OpenSSL advisories](https://openssl-library.org/news/vulnerabilities/)
· [Debian security tracker](https://security-tracker.debian.org/tracker/)

On a host permitted to fetch public package artifacts, the following prepares
the wheelhouse before any container runs. Supply the independently approved
digest first. The Windows development environment remains unchanged.

```powershell
$stage3bApproval = '<independently approved lowercase SHA-256 of the wheel lock>'
$stage3bLock = Get-Item -LiteralPath 'local_ai_linux/linux-amd64-cu126.lock.json'
if ((Get-FileHash -LiteralPath $stage3bLock.FullName).Hash.ToLowerInvariant() -cne $stage3bApproval) { throw 'Lock differs from approval' }
$stage3bWheels = Join-Path ([System.IO.Path]::GetTempPath()) ('marketpilot-stage3b-wheels-' + [guid]::NewGuid().ToString('N'))
New-Item -Type Directory -Path $stage3bWheels -ErrorAction Stop | Out-Null
$stage3bPins = Get-Content -LiteralPath $stage3bLock.FullName -Raw | ConvertFrom-Json
foreach ($stage3bPackage in $stage3bPins.packages.PSObject.Properties) {
    $stage3bWheel = $stage3bPackage.Value
    $stage3bTarget = Join-Path $stage3bWheels $stage3bWheel.wheel
    Invoke-WebRequest -Uri $stage3bWheel.url -OutFile $stage3bTarget -MaximumRedirection 0 -UseBasicParsing -ErrorAction Stop
    if ((Get-FileHash -LiteralPath $stage3bTarget).Hash.ToLowerInvariant() -cne $stage3bWheel.sha256) { throw 'Wheel hash differs' }
}
Copy-Item -LiteralPath $stage3bLock.FullName -Destination $stage3bWheels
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
$stage3bWheels = '<absolute path to the reviewed wheelhouse>'
$stage3bModel = '<absolute path to the reviewed 15-file model copy>'
$stage3bApproval = '<independently approved lowercase SHA-256 of the wheel lock>'
docker build --platform linux/amd64 --network none --pull=false --target gpu `
  --build-context "wheelhouse=$stage3bWheels" --build-arg "APPROVED_LOCK_SHA256=$stage3bApproval" `
  -t marketpilot-stage3b-gpu:local local_ai_linux
$stage3bGpu = docker image inspect marketpilot-stage3b-gpu:local --format '{{.Id}}'
python -B local_ai_linux/supervisor.py gpu $stage3bGpu --model $stage3bModel `
  --approved-lock-sha256 $stage3bApproval --gpu-proof
```

The opt-in live regression cancels a real inference, verifies eviction of the
container, and checks that a fresh instance can run the same fixed request.
Use the same disposable, reviewed model copy and image.

```powershell
$env:MARKETPILOT_LINUX_GPU_IMAGE = $stage3bGpu
$env:MARKETPILOT_LINUX_GPU_MODEL = $stage3bModel
$env:MARKETPILOT_LINUX_GPU_APPROVAL = $stage3bApproval
python -B -m unittest discover -s local_ai_linux -p test_runtime.py -k RealGpuRuntimeTests
Remove-Item Env:\MARKETPILOT_LINUX_GPU_IMAGE,Env:\MARKETPILOT_LINUX_GPU_MODEL,Env:\MARKETPILOT_LINUX_GPU_APPROVAL
```

The GPU command first tests the GPU container boundary without mounting the
model. The benchmark then uses 20 fixed synthetic requests at 512×512, FP16,
and 20 steps. It records sandbox startup and model loading separately from
per-frame duration, allocator peaks and sampled total device memory. Before
integration, require the live checker evidence, GPU-specific cancellation and
memory recovery on the target driver, and an independent review of the device
boundary and supply chain. There is no application setting in this stage that
enables real GPU inference.

## Verification on the RTX 3060 Laptop GPU

Docker Desktop with WSL2 and driver 610.60 completed 20 isolated synthetic
generations. Sandbox startup was 0.64 s and offline verification/model load
took 106.26 s. Per-frame p50 was 3.84 s and p95 was 4.06 s. Peak allocated,
reserved and sampled device-wide memory were 2.32, 2.56 and 3.60 GiB.
Three seccomp filters were active. AppArmor was unavailable on this engine.

The live checker ran once for every returned frame. Missing, failed and
rejected checker outcomes were covered by deterministic tests. The real
cancellation test removed the stopped GPU container and a fresh instance
returned a frame. The Linux cgroup OOM test used the fake image. A real CUDA
allocator OOM and a live positive classifier decision remain unverified.
