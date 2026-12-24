# Stage 3E independent security approval package

This document governs the original two-party policy. The separate
[private local MVP procedure](LOCAL-MVP.md) requires explicit CLI selection,
its own provisioned owner key and a different signed scope. Neither policy
accepts a grant from the other. The evidence below remains advisory for the MVP.

**BLOCKED — INDEPENDENT SECURITY APPROVAL REQUIRED.** This package describes
the candidate and the proposed bounded test. The reviewer must supply their
own approval record. The current application and demo have no real GPU route.

## Product photo candidate ? review evidence only

The 20-step parent and its grants are historical. The new image uses the
same SD 1.5 revision, 15 verified model files including the safety checker,
and base wheel inventory. One new layer replaces three application sources
and the Linux Pillow native math module, wheel build metadata and RECORD.
The pinned CUDA, codec and model payloads are inherited. The base lock alone
does not attest to the backport. Verify the complete derived image ID too.

| Evidence | SHA-256 |
| --- | --- |
| Profile | `0a708767a9df7e8f17bd8c3cf9928865b5cbb2a7a1c2927664ae75f06ed98e79` |
| Image | `sha256:76e88d9655a43e1066e97bfb4822660ac5238c6e28b087966148f4947e1ba5a3` |
| Added layer, uncompressed | `bb19c4ed28c9ae96aad62777523d7e2f3d7672547779cc8610f789d3eae639a7` |
| Photo policy, negative prompt and steps | `1664e2c9e5ac12d370b6bcb03a9f27541634501cf15ed10895f7b5841c10df46` |
| Windows backport wheel | `159803db7910d081132da1abf9feb8fa2b6fed8012eedf0659c0d063457d9873` |
| Linux backport wheel | `2aafa1016a6652f0a68d6e5a49ccc2e86c799bc874394e5bd40ad5eee0b75379` |

### Reproduce the review without GPU execution

From the root on Windows with Docker already running, use an empty private
build directory. No model, credentials, signing material or GPU are needed.

```powershell
$build = Join-Path $env:TEMP ('mp-pillow-' + [guid]::NewGuid().ToString('N'))
$python = (Resolve-Path backend\.venv\Scripts\python.exe).Path
& $python -IB backend/scripts/pillow_backport.py windows $build
& $python -IB backend/scripts/pillow_backport.py linux $build
& $python -B -m local_ai_linux.build_photos $build --verify sha256:76e88d9655a43e1066e97bfb4822660ac5238c6e28b087966148f4947e1ba5a3
```

Verify every exit code. The last command checks the parent's ordered layers,
identical configuration and six exact files using a stopped container.
Omitting `--verify` creates a separate candidate from the pinned local
parent and requires fresh identity review. The historical Dockerfile alone
does not produce the reviewed candidate.

The [upstream advisory](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)
identifies 13.1.0. PyPI supplied only 13.0.0 on December 24. Backport the
[verified arithmetic change](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08)
onto the 13.0.0 sdist. This avoids importing unrelated C changes.
`scripts/pillow_backport.py` pins source, upstream wheels, corrected C
source, compiler inputs, native outputs and derived wheels. Two builds
matched byte for byte per target on the review host. Both corrected modules
passed the signed-integer division and remainder regressions. Use only the
attested builds. The 13.0.0 release remains affected and version scanners
will report it. Do not ignore the finding or infer clearance of any other
installation, production image or historical layer. Repeat review when
official wheels become available.

The CPU probe with no GPU or model checked the candidate's native module
before applying the CPU-only Landlock policy, which denies dependency access.
It observed three seccomp filters, AppArmor inactive and Landlock ABI 7.
The real worker must independently pass its GPU boundary before model load.
The signed workflow checks Ollama is idle both under its host hold and again
before loading SD. CPU checks do not demonstrate CUDA, checker execution,
GPU cleanup or photo quality. No fresh full-image vulnerability scan was
performed. Retain the parent findings below for risk review.

### Scope and provenance

One new fixed-length operation carries a server-derived seed and at most 350
ASCII bytes of reviewed English visual direction. No business identifiers,
campaign fields, credentials or uploaded media are passed alongside it.
A changed direction fails signature or dispatch binding. The boundary rejects
bad lengths, product mismatches, invalid text and tokenizer truncation.
Filtering cannot prove that arbitrary prose is factual, safe or non-sensitive.
Review synthetic inputs manually. There is no predefined product catalog.
Only the photo scope permits this owner-defined direction. See
[LOCAL-MVP.md](LOCAL-MVP.md) for the exact procedure.
A successful checked RGB frame becomes a lossless private PNG. Validate the
digest and view the raw photo before approval. A distinct opt-in CPU request
can create a separate branded draft only after approval. Preserve the
original and both provenance documents. No automatic retry or publishing.

## Historical Stage 4B.3 candidate — BLOCKED, NON-AUTHORIZING

Built on 2026-12-16, rescanned on 2026-12-18, reviewed on 2026-12-20. The following
IDs document the parent of the photo build. The historical
Stage 3E and 4B.2 evidence below does not clear this build. Never carry a signature
forward. Stage 4B.2 commit `6933bb9ab3542ebc00078d2bc3d72e15033e8cc1` predates
the new profile. Bind a future clean, reviewed, CI-passing commit including the
verified public anchors. Both browser trust maps are empty. No decision has been made.

| Current item | SHA-256 |
| --- | --- |
| Canonical profile | `b7bf508b9a07f130cb33705c03559faecd95443ee3a3e58f0eaa4daa32a7f9c1` |
| Docker image ID / index | `sha256:903e3579041eca57725088239686dda703d0adeaa5db29fa32bee81bca5dcb68` |
| Linux AMD64 manifest | `sha256:a444d3195d644dc244acc44285991f4e87bbd86c73bd85308520e950c74aced4` |
| Config | `sha256:fabfc501d9395ffcf349dd44f6f77e418cce43957bfa74cf5030500b50f0385b` |
| Model manifest | `999f1489ec3e42ce17d4217161b2dbf9f26c7169b632a7470cfdff0858a98038` |
| CUDA 12.6 wheel lock | `5d71b9f803d7b922147c35c635d3d6c801d472e52595a8bd7953ab2f1dcbdbf8` |

The local cache check verified all 15 files (5,482,652,200 bytes) for SD 1.5
revision `451f4fe16113bff5a5d2269ed5ad43b0592e9a14`. The image has no weights.
All 23,214 regular dependency files and six application files matched the prior image.
The CUDA layer diff ID is `sha256:f229b3aac7d3841c364a9946fbeb3de0ca12f653037637f8d08d6f60ae75b1c5`.
The image's runtime.py hash is `67696eaddf70a9292cf7d31166020b10f1da098ea47254f0a11e6b8541c0c834`.
The following review supersedes older startup observations for this image.

### Preliminary review follow-up, 2026-12-20

**Source.** Extracted from an unstarted container by immutable image ID.
The 9,023-byte runtime matches Git `e084c062922323351151d9a39cb692144a73db90`
exactly. The 9,264-byte version at `b34139cfe11ed30e7a8ce7ea98118eebbbde72c2`
has SHA-256 `a0d55c92926579f6d6a722fb980bc46cc82dff9d04490f804ad075fa46f9f2a7`.
One hunk differs. The checkout adds package-relative imports for host tooling.
Both direct scripts insert the same resolved, read-only application directory
and import identical symbols. The remaining edits are indentation, a comment
and a blank line. The prefix (168 bytes) and suffix (8,523 bytes) are identical.
Boundary, bundle, protocol, wheel lock and model manifest match exactly.
See the private byte comparison and image-to-source unified diff. No rebuild.

**Scanner and contents.** All three original December 18 raw files below were
recovered and verified against their full hashes. Restrict the originals to
authenticated reviewers. The findings contain local path metadata. In addition
to the full inventory, two non-root CPU runs checked 29,633 names including
172 links under /usr, the app, dependencies and model. Neither Module/Load.pm
nor the sqlite3 CLI was found. Python's sqlite3 directory and native SQLite
library are distinct from the CLI. Perl File::Path 2.18 was confirmed present.
The advisory assessment recommends considering the residual risk only for
this fixed request. The independent human reviewer and the owner must each
decide whether to accept that scope or require remediation, rebuild, rescan
and renewed review. Neither decision is recorded here. On a rebuild assess
omitting the nine CPython test extensions
and _tkinter, then repeat dependency and safety checks.

**Startup.** The original image ran twice with a CPU-only diagnostic instead
of the production entrypoint. The diagnostic used the full candidate cgroup
limits, no GPU requests or device nodes, read-only dependencies and model,
the CPU mount allowlist and no driver write grants. Python 3.12.16 imported
the pipeline and dependencies without pip or ensurepip. All 71 locked versions
and 15 model files matched. The actual checker on CPU FP32 returned one false
flag and unchanged uniform gray pixels per run. Both exited 0 without OOM and
were removed. No diffusion inference, GPU initialization or GPU attestation.

**Pre-load.** Regenerate host_id using describe on the final trusted checkout.
Both signatures cover the same host_id digest of Windows identity and the
single local NVIDIA inventory row (index 0, UUID, model, memory and driver).
Only the UUID from that verified observation selects the worker device.
There is no separate selector field. Keep host inventory, Docker command lines
and inspection output private. Require [Docker selection by UUID](https://docs.docker.com/engine/containers/gpu/)
and exactly that one DeviceID before start and on the running container
before LOAD. Reauthenticate the host binding after the sandbox probe.
Require exactly three active seccomp filters, AppArmor inactive and Landlock
ABI 7 on this host. Abort on drift or unsupported selection, without index
or all-device fallback. [WSL GPU filtering limitations](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
remain relevant. This relies on the trusted host driver and Docker device
mapping. The image protocol does not attest a physical UUID inside the container.
If independent device-level attestation is required, stop and review a new
protocol and profile. Keep single-use accounting and no automatic retries.

### Patch provenance and offline reproduction

[Dockerfile.stage4b3](Dockerfile.stage4b3) uses the eight common verified parent
layers, installs three exact Debian packages offline as build-only root and flattens
the patched filesystem before copying the frozen dependencies and lock. No registry
fallback or package resolution is required. Retain the previous image and CPU-only
test target as historical dependencies. Do not substitute either for this candidate.
The unchanged CPU fixture still has the earlier package exposure. Keep it isolated
and synthetic until separately rebuilt and re-pinned.

The trixie-security InRelease dated 2026-12-15 21:13:20 UTC (expires Dec 22
21:13:20 UTC) verified with the [Debian security key](https://ftp-master.debian.org/keys.html)
`5E04A1E3223A19A20706E20F9904613D4CCE68C6`. Signed main/binary-amd64/Packages.xz
was 329,280 bytes, SHA-256 `2197ec46290cdc4d5cb8419d0037cb8ca17027a92c0d3e52468b52fcf0a1d758`.
The three package hashes in the recipe matched that index. Recheck current signed
metadata and freshness before a new build. Stop on a mismatch. Place only the three
verified files in a fresh private external absolute directory under `$work\patches`.
Use [Debian security](https://deb.debian.org/debian-security/pool/updates/main/)
paths relative to that URL.

| Local file | Debian pool suffix |
| --- | --- |
| libzstd1.deb | libz/libzstd/libzstd1_1.5.7+dfsg-1+deb13u1_amd64.deb |
| login.defs.deb | s/shadow/login.defs_4.17.5-0+deb13u1_all.deb |
| passwd.deb | s/shadow/passwd_4.17.5-0+deb13u1_amd64.deb |

PowerShell from the repository root, in a trusted build environment. Check engine
and parent identities first. Use a fresh tag on every build. Timestamps and build
attestations can change IDs. Re-inventory and review any different ID before use.

```powershell
$py = "$PWD\backend\.venv\Scripts\python.exe"
$pipe = 'npipe:////./pipe/dockerDesktopLinuxEngine'
$fake = 'sha256:73eed53183379d02ac91ee09557bf27024408bd94a21a0a41258cb4af0525c73'
$gpu = 'sha256:0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0'
docker --host $pipe image save --platform linux/amd64 -o "$work\fake.tar" $fake
if ($LASTEXITCODE) { throw 'Missing CPU parent' }
docker --host $pipe image save --platform linux/amd64 -o "$work\gpu.tar" $gpu
if ($LASTEXITCODE) { throw 'Missing GPU parent' }
& $py -B local_ai_linux/prepare_rebase.py $work "$work\fake.tar" "$work\gpu.tar"
if ($LASTEXITCODE) { throw 'Invalid inputs' }
$layout = $work.Replace('\','/')
$tag = 'marketpilot-stage4b3-gpu:candidate-' + [guid]::NewGuid().ToString('N')
docker --host $pipe build --platform linux/amd64 --network none --pull=false --target gpu `
  --build-context "sourcegpu=oci-layout://$layout/gpu@sha256:712adfbf1526bcc0e63656d9955ab719e009bd909fdc6dfb0f541706a7324251" `
  --build-context "sourcefake=oci-layout://$layout/fake@sha256:940999fe71c4f398716cc077c6ad904227a037985d57a7e9b8ef11c6805afc04" `
  --build-context "patches=$work\patches" -f "$work\Dockerfile" --iidfile "$work\candidate.id" -t $tag local_ai_linux
if ($LASTEXITCODE) { throw 'Build failed' }
$id = Get-Content "$work\candidate.id" -First 1
docker --host $pipe image inspect $id --format '{{.Id}} {{.Os}}/{{.Architecture}} {{.Config.User}} {{json .RootFS.Layers}}'
```

Use the Stage 4B.2 bounded scan block below **starting at image inspect** with
the current ID and empty audit directory, keeping all age and timeout checks.
Compare the engine's ordered diff IDs against [stage4b3-scan.json](stage4b3-scan.json).
The archive proves the selected manifest and config separately from the local
index. Preserve raw reports under controlled access. Never commit scanner logs.

### Current scan — 2026-12-18, clearance withheld

Grype 0.122.1 reported a valid v6.1.11 database built 2026-12-18T06:20:06Z.
The bounded directory scan finished in 243 seconds. The four layer digests and
diff IDs match the candidate. Rechecked every staged regular file against the
inventory. Only seven Windows staging aliases changed (240 total, no ELF or
wheel metadata renamed). The content hashes and original paths all match.
Preserve the restricted evidence separately from the repository.

| Evidence | SHA-256 |
| --- | --- |
| Inventory | `38d9470d16e55da1ad28e7a92f90bbb061aafcd6eb4b1459b59e9fa774d790d5` |
| Findings | `ae470c1d4cf4a568d0c78b972ad6485605c2f15b70005c54474a6601a704019a` |
| Scanner log | `802cba79a2464a2811f34438f5a75741a5bc4bbe549526336596b8f1d1a403ca` |

179 catalogued packages, 220 raw matches, 101 advisory IDs and 214 component
rows (2 critical, 62 high, 74 medium, 15 low, 61 negligible). The refreshed
result contains all 204 rows in the fixed-date comparison below plus exactly
these ten new rows. All ten belong to layer 0 of the final filesystem.

* **Likely source-package false positives.** The two critical perl-base matches
  [151128](https://security-tracker.debian.org/tracker/CVE-2026-151128) and
  [151129](https://security-tracker.debian.org/tracker/CVE-2026-151129) require
  Module::Load. No Module/Load.pm in any member or link target. The high
  libsqlite3-0 [119586](https://security-tracker.debian.org/tracker/CVE-2026-119586)
  requires the SQLite shell's .recover command. No shell binary is present.
  The sqlite3 directory is Python's library. Recheck runtime mounts and bundled
  implementations before closing any finding.
* **Present, restricted-path assessment below.** perl-base ships File::Path 2.18, below
  2.21. CVE-2026-139841, 139842, 139843 and 139845 cover file permission
  changes, resource exhaustion and blocking operations. The application has no
  intended Perl invocation, user-selected paths or writable shared directory.
  Require a patched Debian package, verified removal or explicit residual-risk
  decision. The libsqlite3-0 [FTS5 issue](https://security-tracker.debian.org/tracker/CVE-2026-152923)
  needs SQL execution. The runtime accepts no SQL or database files. The low
  libc-bin and libc6 [resolver matches](https://security-tracker.debian.org/tracker/CVE-2026-148716)
  involve DNS replies under RES_NOAAAA. Keep networking denied. Confirm these
  assumptions under the actual identity and check for vendor fixes before use.
* **Historical layers and backports** are assessed separately below. No pip,
  Zstandard 124851 or shadow 135901 recurrence. The new feed adds findings
  without changing image bytes. No waiver, driver or native library clearance
  follows from these results. Refresh again on expiry or material changes.

### Technical disposition for this immutable profile only (2026-12-18)

This assessment covers one synthetic browser request at the image and profile
IDs above. It grants no approval. Reopen on any change to image, entrypoint,
mounts, initialization, model inputs or sandbox. Do not generalize to build
tools, an interactive shell or another workload.

* **Module::Load, affected component absent.** CVE-2026-151128 and
  CVE-2026-151129 match the Debian source package. Case-insensitive inventory
  search of all 30,620 paths and 502 link targets found no Module/Load.pm
  or libperl. No .par, .zip, .whl or .jar members by suffix. Rehashed 12,098
  Python sources and 928 ELF files in the four-layer inventory and searched
  their bytes for Module/Load.pm, package Module::Load;, libperl.so,
  File::Path and /usr/bin/perl. Zero matches. No basis for a rebuild solely
  for either critical match. Static searches cannot exclude renamed, embedded
  or dynamically supplied code. Verify actual mounts before loading.
* **File::Path, affected code present, no reachable call identified.**
  /usr/lib/x86_64-linux-gnu/perl-base/File/Path.pm is 2.18, SHA-256
  `5ed8eb2a8f5f1c3d40caec1f3104174880f8c653f87daa9927facaaa8e0cc9e5`.
  The [four advisories](https://www.openwall.com/lists/oss-security/2026/12/14/19)
  require Perl make_path or remove_tree. The Python entrypoint accepts two
  category bytes and a bounded seed, no pathname. No Perl call in the four
  packaged Python sources. Before inference imports, runtime.py serve calls
  boundary.py prove_boundary. The [Landlock](https://docs.kernel.org/userspace-api/landlock.html)
  ruleset handles EXECUTE without granting it, including under /usr. The
  root and model are read-only, scratch is private, bounded and noexec.
  These restrictions apply after confinement and do not prevent arbitrary
  in-process interpretation. Treat this as mitigated only for that fixed
  path, subject to independent confirmation of startup and containment.
  No risk acceptance recorded. If a Perl path exists or the reviewer requires
  elimination, use a signed Debian fix or remove the dependency in a fresh
  candidate. Reverify the image, rescan and bind a new profile and decision.
* **SQLite, library present.** No shell. The other library matches include
  FTS, R-Tree, sessions, changesets and SQL parsing. No SQL, database file,
  extension selection or user storage enters the inference protocol. Keep
  transitive library use in scope. The operator's host replay ledger is a
  separate component outside this image.
* **CPython and native residuals.** The Windows tar-filter finding 107784
  is platform-inapplicable here. No mail, HTTP cookie, certificate retrieval,
  user-selected resource, base64 request or archive extraction interface.
  Recheck transitive calls and branch backports before accepting the other
  matches. Fixed frame sizes alone do not rule out C++ aligned-allocation
  or heap operations in PyTorch. Retain the native findings below for
  independent review. File scans do not cover the host driver.

### Fixed-date comparison and residual exposure

Same Grype 0.122.1 and database (2026-12-12T06:22:59Z) at both scan times.
This is a controlled comparison. Use the newer assessment above for triage.
The four verified layers completed directory scanning in 292 s under the same
limits. All 27,187 regular files were hashed. 233 alternate paths included no
ELF or wheel metadata. No whiteouts. Links were recorded and not followed.

| Measure | Stage 4B.2 | Stage 4B.3 |
| --- | ---: | ---: |
| Layers / catalogued packages including repeats | 10 / 433 | 4 / 179 |
| Raw matches / distinct identifiers | 909 / 121 | 210 / 92 |
| Component-version-advisory rows | 310 | 204 |
| High / medium / low / negligible rows | 105 / 108 / 22 / 75 | 61 / 69 / 13 / 61 |
| Final dpkg packages / pinned Python distributions | 87 / 71 | 87 / 71 |

No new package-name/advisory pair appeared. Of 29 IDs removed, 21 were absent
from the previous final-package approximation (last dpkg snapshot, Python and
gzip, excluding replaced OpenSSL 3.5.9). That comparison is **100 → 92** IDs.
Source names such as gcc-14 and systemd recur alongside installed binary packages.
Neither counts nor severity ratings establish runtime reachability.

* [Zstandard CVE-2026-124851](https://security-tracker.debian.org/tracker/CVE-2026-124851)
  fixed by libzstd1 1.5.7+dfsg-1+deb13u1. [Shadow CVE-2026-135901](https://security-tracker.debian.org/tracker/CVE-2026-135901)
  remediated by passwd/login.defs 1:4.17.5-0+deb13u1. No UID/GID mapping tools.
* Removed pip 25.0.1, entry points and ensurepip including bundled installer.
  All six runtime pip advisories disappeared (GHSA suffixes 4xh5-x5gv-qwph,
  58qw-9mgm-455v, 6vgw-5pg2-w6jp, jp4c-xjxw-mgf9, qwm4-qh6w-59xr,
  wf93-45jw-7689). Archive parsing, path traversal, update and index risks still
  matter for the original build. Reverify wheel provenance before clearance.
* The 61 high rows cover 18 IDs. Debian gzip 1.13-1+deb13u1 fixes
  [41991](https://security-tracker.debian.org/tracker/CVE-2026-41991) and
  [41992](https://security-tracker.debian.org/tracker/CVE-2026-41992) despite
  upstream binary version matches. Perl CPAN/Meta/YAML.pm, Pod/Text.pm and
  Archive/Tar.pm absent (CVE-2026-148636, 82560, 9538). Likely inapplicable,
  retain for review.
* [Debian tracker](https://security-tracker.debian.org/tracker/) triage, 2026 IDs
  unless stated otherwise. No expected mount/nsenter path (76642, 78408–78410),
  infocmp (CVE-2025-69720), database/FTS input (119373, 119374, 119379), or
  DTLS (95690). Fixed paths and private mounts reduce ACL race exposure (54369,
  54370). C.UTF-8 limits locale exposure (146837, 146838). These are constraints,
  not fixes. Review actual call paths and require patches or explicit disposition.
  Prioritize libstdc++ 14.2.0-19 (102010, 95619) because native code is loaded.
* Fourteen CPython 3.12.16 binary findings remain. Grype fixed-version suggestions
  on other branches do not establish 3.12 fixes. Check the [3.12 security changelog](https://docs.python.org/3.12/whatsnew/changelog.html)
  including 16052, 115791, 124249, 116566 and 115559. No intended web cookie,
  archive CLI, resolver or mail input. Require per-ID branch review and rebase if
  applicable. No complete native clearance. Of 928 ELF files, 664 mapped to
  dpkg, 182 matched wheel RECORD hashes, and 82 unchanged /usr/local files lack
  package attribution. Require trusted upstream evidence for those files, nested
  components, statically linked codecs and CUDA libraries. Only 23 ELF paths
  changed (libzstd and 22 shadow tools). Directory coverage cannot attest driver
  mounts, dynamic linkage, Linux link behavior or absence of vulnerabilities.

#### CPython 3.12.16 triage, 2026-12-20

The following assessment concerns the Linux inference container only.
These CVE records describe input requirements. A fix listed for a different
branch does not establish a backport. Require independent review of indirect
calls during model imports before accepting a constrained-path disposition.

| CVE records | Relevant boundary for this attempt |
| --- | --- |
| [2026-107784](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/107xxx/CVE-2026-107784.json) | Windows tar extraction behavior does not apply inside the Linux image. |
| [2026-115791](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/115xxx/CVE-2026-115791.json), [2026-3479](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/3xxx/CVE-2026-3479.json) | No archive CLI invoked or client-supplied package path. The pkgutil entry is disputed. Keep imports and resource names fixed. |
| [2025-12781](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2025/12xxx/CVE-2025-12781.json), [2026-3446](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/3xxx/CVE-2026-3446.json) | Binary request framing accepts no base64 strings. Verify any dependency metadata decoding remains limited to the pinned files. |
| [2025-15366](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2025/15xxx/CVE-2025-15366.json), [2025-15367](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2025/15xxx/CVE-2025-15367.json), [2026-115559](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/115xxx/CVE-2026-115559.json) | No IMAP or POP commands, sessions or STARTTLS traffic. |
| [2026-103995](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/103xxx/CVE-2026-103995.json), [2026-124249](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/124xxx/CVE-2026-124249.json), [2026-16052](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/16xxx/CVE-2026-16052.json), [2026-6019](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/6xxx/CVE-2026-6019.json) | No HTTP response parser, cookie handling or script output in the protocol. Preserve offline-only loading. |
| [2026-116566](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/116xxx/CVE-2026-116566.json), [2026-19552](https://raw.githubusercontent.com/CVEProject/cvelistV5/main/cves/2026/19xxx/CVE-2026-19552.json) | No caller-chosen hostname, port or certificate request. Deny connections before loading dependencies. |

### Host clearance and the single browser attempt

**2026-12-20. Host maintenance passed. Real inference remains blocked.**
The December 18 scan above remains the last vulnerability snapshot. The
December 15 host table below is historical. No new runtime or driver was
installed for this review.

| Check | Observed on the maintained host | Scope |
| --- | --- | --- |
| Windows 11 26H2 | [KB5143579](https://support.microsoft.com/en-us/servicing/os/windows-11/2026/12/kb5143579-windows-11-24h2-25h2-26h2-security-update), build 26300.10251 | Servicing and recovery checks passed. |
| Docker Desktop / Engine | [4.103.0](https://docs.docker.com/desktop/release-notes/) build 249122 / 29.10.2 | Signed Windows installer matched [vendor SHA-256](https://desktop.docker.com/win/main/amd64/249122/checksums.txt) `f4466956220afa71a3faaba6ee37b695dba9ec5e26f8e59081556f107dd9f81a`. |
| WSL2 | [3.0.5.0](https://github.com/microsoft/WSL/releases/tag/3.0.5), kernel 6.18.58.1-1, effective engine 6.18.58.1-microsoft-standard-WSL2 | Meets Docker's 3.0.3 minimum for its CVE-2026-112917 fix. Version checks alone cannot establish every kernel backport. |
| GeForce RTX 3060 Laptop | 6144 MiB, Windows R610 610.60 | Device 0 matched from the host and pinned CUDA diagnostic. Diagnostic removed. No inference or model load. |
| Runtime | Four ordered diff IDs match stage4b3-scan.json, linux/amd64, 65532:65532 | Profile, manifest, lock and 15 cached model files reverified. Original and replacement images preserved. |

The separate CPU-container browser regression on this engine reported three
seccomp filters, AppArmor inactive and Landlock ABI 7. All three CPU containers
reported stop, removal and reservation release. This does not attest to the
GPU process, host driver isolation or safety-checker execution.

**Preservation.** The three historical PG16 archives and globals restored in
a separate disposable instance. Table, row count, constraint, index and
pg_amcheck checks passed. The original Hyper-V disk was confirmed present
by the operator and was never mounted for this check. Snapshot recovery
cannot attest to its current contents. Keep private evidence outside Git.
Never switch engines or reuse an existing database for this demonstration.

**Decision required before signing.** Review these paths in the fixed build.

* Require independent confirmation of the Module::Load and SQLite shell
  inventory exclusions. Treat the [File::Path](https://security-tracker.debian.org/tracker/CVE-2026-139841)
  code and [SQLite FTS5](https://security-tracker.debian.org/tracker/CVE-2026-152923)
  library as present. Debian still lists affected trixie sources. Verify that
  startup, mounted inputs and transitive imports cannot invoke those paths.
* Debian lists gcc-14 14.2.0-19 as vulnerable for
  [102010](https://security-tracker.debian.org/tracker/CVE-2026-102010) and
  [95619](https://security-tracker.debian.org/tracker/CVE-2026-95619).
  Review native allocation paths, CPython branch fixes, unassigned ELF files
  and injected driver libraries. Record per-finding evidence and disposition
  against the restricted scan. Reject, or remediate and rebind the build,
  if exposure cannot be bounded. No blanket exception based on synthetic input.
* R610 meets the two Windows GeForce thresholds in the historical table.
  [NVIDIA bulletin 5950](https://github.com/NVIDIA/product-security/blob/main/2026/5950/5950.md)
  lists Linux products for CVE-2026-65152. Verify continued OEM support,
  historical credential exposure and shared WSL kernel/device risk separately.
  Require a dedicated session and the pre-load probes. Stop on unexpected
  mounts, device selection, checker failure or uncertain cleanup.
* The trusted signed scope includes only the fixed campaign, one image and,
  if selected, one CPU video using the exact approved image. Review the
  512-square postcomposition resize in backend/app/services/creative.py and
  the one-use admission and owner decisions in backend/tests/browser_gpu_case.py.
  The immutable container profile does not attest to the host application.
  Bind the final application commit separately. See **Browser-only handoff**.

### Read-only host checks and optional disposable diagnostic

For reproduction only. The completed diagnostic tested visibility. Use only
the cached NVIDIA CUDA 12.6.3 base Ubuntu 24.04 index below after checking
its AMD64 manifest
`sha256:6b3201183858bad08441837f5a5efc2c75290135cc25fcc87d9ff763190cfd09`.
Stop on any mismatch.

```powershell
Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' | Select-Object DisplayVersion,CurrentBuild,UBR
wsl.exe --version
(Get-Item "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe").VersionInfo.FileVersion
$pipe = 'npipe:////./pipe/dockerDesktopLinuxEngine'
docker --host $pipe info --format '{{.ServerVersion}} {{.KernelVersion}}'
if ($LASTEXITCODE) { throw 'Engine unavailable' }
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader
if ($LASTEXITCODE) { throw 'Host GPU unavailable' }
$cuda = 'docker.io/nvidia/cuda@sha256:c87e78933f4c16e3272123bf2f75537306596d0fbaa395a29696a22786e5ee0e'
$diag = 'mp-cuda-check-' + [guid]::NewGuid().ToString('N')
docker --host $pipe run --name $diag --pull=never --platform linux/amd64 --rm --network none --read-only `
  --cap-drop ALL --security-opt no-new-privileges --user 65532:65532 --gpus device=0 `
  --pids-limit 64 --memory 512m --cpus 1 --entrypoint nvidia-smi $cuda `
  --query-gpu=name,driver_version,memory.total --format=csv,noheader
if ($LASTEXITCODE) { throw 'Diagnostic failed. Reconcile the named container.' }
$left = docker --host $pipe container ls -aq --filter "name=^/$diag$"
if ($LASTEXITCODE -or $left) { throw 'Removal unconfirmed' }
```

## Historical Stage 3E candidate (superseded)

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
  standalone diagnostic GPU request is device 0. The authenticated worker
  instead pins the observed device UUID as described above. Docker uses a fixed local endpoint and an empty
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

The critical-path remediation re-inspected the same local Linux AMD64 image
ID and lock label, and retried Scout `1.24.0` against that immutable ID with
an isolated temporary cache and a 180-second limit. It timed out at `Storing
image for indexing` and returned no SARIF result. The prior Grype layer limit,
Perl package evidence, and shared WSL2/NVIDIA exposure remain open for review.
The host still reports RTX 3060 Laptop GPU, driver `610.60`, and 6,144 MiB VRAM.

## Proposed execution scope and recovery

The scope is `stage3e-disposable-synthetic-only`. A single-use authorization
can cover one attempt to seal and review a synthetic draft, with an optional
second case that cancels after INFER dispatch. The first case must pass before
the second begins. Each uses a disposable PostgreSQL 16
cluster at revision `8ea51c427b39`, a randomized `marketpilot_it_…` schema and a
temporary private media root. No changes to existing databases or media are
in scope. Browser and API callers cannot select the GPU provider.

The opt-in fixture verifies the signed scope, approved isolation root, Docker
daemon, pinned image, exact PostgreSQL container, tmpfs data directory and
random loopback port before creating an engine or writing to the database.
The subsequent connection checks verify PostgreSQL's system ID, database,
schema, user and endpoint on the same connection before work can proceed.
Alembic receives that guarded connection. The application repeats its existing
database scope checks before admission, claiming and publication.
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

The Windows launcher also uses the shorter of the signed run budget (up to
900 seconds) and time to approval expiry. It reserves the final 60 seconds for
cleanup. The worker combines this deadline with its per-attempt bounds. A
kill-on-close Windows Job Object contains the test process and host-side Docker
clients. The test process waits for assignment before starting pytest. A lost
watchdog or hard timeout stops the host-side process tree. Docker owns the
container separately. Any unconfirmed container or driver state requires
reconciliation, with the durable holds and staging evidence preserved.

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
- The critical-path regression run passed 102 tests against disposable
  PostgreSQL with two GPU cases skipped. Five negative preflight cases
  covered invalid approval, daemon, endpoint, cluster and actual connection
  identity. They executed no write statements. The connection-binding
  regression migrated the intended schema on the guarded connection. The
  Windows watchdog was exercised with a synthetic process and descendant.

## Stage 4B.2 evidence, 2026-12-15 — NON-AUTHORIZING

**NO-GO.** Supplemental assessment of baseline `c566a219b04aaec54117e6525cee507cf5131009`.
Sign only a later, clean, fully reviewed commit. No risk has been accepted, no key installed,
no live worker run and no historical backend decision extended. All commands and schemas
below are illustrative and non-authorizing. Keep the earlier scan failures as history.

### Image and host decision

* Docker Desktop reported the OCI index above on linux/amd64. A platform-specific
  Docker save selected the pinned manifest and config. All ten compressed sizes and
  SHA-256 digests, gzip-expanded diff IDs and the engine's ordered RootFS.Layers matched.
  The platform export does not establish index publisher authenticity or verify other platforms.
* [Machine-readable findings](stage4b2-scan.json) contain the ten identities,
  per-package matches, layer numbers (zero-based), unassigned ELF hashes and original
  report hashes. Keep the raw inventory, report and log in controlled evidence storage.
  Reproduce with an empty private scratch directory and the verified Grype release above.
  The scan used Grype 0.122.1, Syft 1.57.2, DB v6.1.10 built 2026-12-12T06:22:59Z.
  Revalidate the DB before each review and refresh via trusted channels if stale.
  Directory scanning is a [supported Grype source](https://oss.anchore.com/docs/reference/grype/cli/).
* The previous Scout timeout and archive guard remain unresolved. Instead of feeding
  a multi-GiB member to the cataloger, the inventory streamed each verified gzip
  separately with a 900 s deadline, 5 GiB archive, 10 GiB per layer, 12 GiB total,
  <2 GiB per file and 200,000 entry caps. Each layer occupied its own directory.
  No image process ran. Grype's protections stayed on, with two Go processors,
  a soft 2 GiB Go heap target and a 600 s process timeout. The scan finished in 225 s.
* 31,647 entries, 28,014 regular files hashed, no whiteouts. Recorded links without
  materializing them. 248 paths needed alternate staging names on Windows (no ELF,
  METADATA or RECORD among those). Final dpkg status lists 87 packages. Of 84
  dist-info METADATA paths, 71 top-level dependencies matched the lock by name/version,
  12 were nested and one was base pip. Among 1,218 ELF records, 928 remain by final
  path. 664 mapped to dpkg lists, 182 matched wheel RECORD hashes, 82 were outside
  both inventories under /usr/local (CPython, its objects and extensions).
  RECORD consistency alone cannot authenticate a wheel.
* Grype catalogued 433 packages including repeated dpkg snapshots. 909 matches,
  121 distinct advisory IDs, 310 unique type/name/version/advisory rows (105 high,
  108 medium, 22 low, 75 negligible). Only 176 Debian rows map to the last status
  file in layer 4, including 58 high. Earlier replaced OpenSSL and libc versions
  remain in historical layers. **Do not sum matches as exploitable defects.**
  Detection of unknown ELF components, static or bundled codecs, CUDA sublibraries,
  nested packages, renamed paths and link behavior is incomplete. A component SBOM
  from producers plus native version/backport review and final Linux rootfs comparison
  are still needed. No complete vulnerability clearance.
* **Confirmed affected version.** libzstd1 1.5.7+dfsg-1 and libzstd.so.1.5.7 are
  present. [Debian CVE-2026-124851](https://security-tracker.debian.org/tracker/CVE-2026-124851)
  fixes information disclosure in 1.5.7+dfsg-1+deb13u1. Runtime reachability under the
  fixed protocol has not been shown. Rebuild before approval.
* **Likely inapplicable.** [CVE-2026-148636](https://security-tracker.debian.org/tracker/CVE-2026-148636)
  concerns whitespace processing in CPAN::Meta::YAML before 0.021. perl-base
  5.40.1-6+deb13u1 matches the affected source in all four dpkg snapshots.
  Zero matching member names or link targets across all layers, including no YAML.pm.
  No known CPAN metadata parsing path. Keep this finding for reviewer disposition.
  [CVE-2026-135901](https://security-tracker.debian.org/tracker/CVE-2026-135901)
  matched passwd and login.defs but newuidmap and newgidmap are absent.
* **Open findings.** Triage every remaining row, including gzip CPEs, Python 3.12.16,
  pip 25.0.1 (six GHSA matches), runtime libraries and Debian source-level matches.
  No runtime installation is required. Rebase onto an authenticated patched Python
  amd64 image or update the Dockerfile's signed Debian patch set with fresh verified
  checksums for libzstd1 and passwd/login.defs (at least 1:4.17.4-2+deb13u1).
  Remove pip/ensurepip from the final runtime or pin a vetted patched version
  covering all findings (scanner minimum 26.2.0). Keep offline build tools separate.
  Rebuild and rescan both affected targets, refresh platform/config/manifest pins,
  fake test IDs, audit pins and REAL_CONTAINER_CANDIDATE. Recompute the profile and
  revalidate model, lock, checker, sandbox, lifecycle and reproducibility evidence.
  Old signatures, image evidence and profiles cannot authorize that candidate.

```powershell
# Illustrative offline reproduction. $work is a fresh absolute directory outside Git.
# $grype is the verified executable. $db is the trusted scanner DB cache.
$py = "$PWD\backend\.venv\Scripts\python.exe"
$id = 'sha256:0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0'
$pipe = 'npipe:////./pipe/dockerDesktopLinuxEngine'
docker --host $pipe image inspect $id --format '{{.Id}} {{.Os}}/{{.Architecture}} {{json .RootFS.Layers}}'
docker --host $pipe image save --platform linux/amd64 -o "$work\image.tar" $id
if ($LASTEXITCODE) { throw 'Export failed' }
& $py -B local_ai_linux/audit_layers.py "$work\image.tar" "$work\layers"
if ($LASTEXITCODE) { throw 'Unverified archive' }
$env:GRYPE_DB_CACHE_DIR=$db
$env:GRYPE_CHECK_FOR_APP_UPDATE='false'
$env:GRYPE_DB_AUTO_UPDATE='false'
$env:GRYPE_DB_VALIDATE_AGE='true'
$env:GRYPE_EXTERNAL_SOURCES_ENABLE='false'
$env:GRYPE_SEARCH_SCOPE='all-layers'
$env:GOMAXPROCS='2'
$env:GOMEMLIMIT='2GiB'
$p = Start-Process -FilePath $grype -ArgumentList 'dir:layers --distro debian:13 -o json --file findings.json -v' -WorkingDirectory $work -WindowStyle Hidden -PassThru -RedirectStandardError "$work\scanner.log" -RedirectStandardOutput "$work\stdout.txt"
if (!$p.WaitForExit(600000)) { $p.Kill(); throw 'Scan timed out' }
if ($p.ExitCode) { throw 'Incomplete scan' }
& $py -B local_ai_linux/audit_summary.py $work | Set-Content "$work\summary.json" -Encoding Ascii
```

### Host disposition — separate from the image

| Observed locally | Review requirement |
| --- | --- |
| Windows 11 Pro 26H2 26300.10075 | The [November preview](https://support.microsoft.com/en-us/servicing/os/windows-11/2026/11/kb5132057-windows-11-25h2-26h2-update) predates the [December security update](https://support.microsoft.com/en-us/servicing/os/windows-11/2026/12/kb5135566-windows-11-24h2-25h2-26h2-security-update) 26300.10248. Have the administrator patch to a supported current build, reboot and attest. |
| RTX 3060 Laptop 6 GiB, Windows 32.0.16.1060 / 610.60 | NVIDIA's platform-specific [CVE-2026-47505](https://github.com/NVIDIA/product-security/blob/main/2026/5861/CVE-2026-47505.json) and [47585](https://github.com/NVIDIA/product-security/blob/main/2026/5861/CVE-2026-47585.json) list affected Windows GeForce R610 drivers below 610.60. This build meets that threshold. The 616.56 threshold applies to R615. Two findings do not clear the entire branch. Obtain OEM support and current [vendor bulletin](https://www.nvidia.com/en-us/product-security/) mapping, including later advisories and device exposure, before approval. |
| WSL 2.6.1.0, kernel 6.6.87.2-1, engine 6.6.87.2-microsoft-standard-WSL2 | Behind [Microsoft releases](https://github.com/microsoft/WSL/releases). [2.7.1](https://github.com/microsoft/WSL/releases/tag/2.7.1) describes a .NET fix for CVE-2026-26127. Verify runtime applicability and [kernel security backports](https://github.com/microsoft/WSL2-Linux-Kernel/releases) including [CVE-2026-31431](https://nvd.nist.gov/vuln/detail/CVE-2026-31431). Version strings do not establish enabled modules or effective patch status. Require updated WSL and an attested running kernel. |
| Docker Desktop 4.87.0.236836, engine 29.7.2 | In affected ranges for [CVE-2026-123082](https://docs.docker.com/desktop/release-notes/) and [CVE-2026-114409](https://docs.docker.com/security/security-announcements/). Exposure depends on signed-in features and logs. Require a current supported Desktop including 4.97.0 fixes. Keep diagnostics private, have the administrator review historical exposure and rotate affected credentials if warranted. |

No host changes performed. The CPU fake reported three seccomp filters, AppArmor inactive
and Landlock ABI 3. This is not proof under the GPU identity. ABI 3 does not confine
device ioctls. The [WSL driver bridge](https://docs.nvidia.com/cuda/wsl-user-guide/index.html)
still exposes shared kernel and device interfaces. Neither seccomp, Docker network denial,
read-only files, nor a tmpfs cluster makes a dedicated GPU host. The local disposable
design meets the synthetic data separation requirement only. Require a patched, dedicated,
single-operator session without sensitive coworkers, tenants, production credentials or
unrelated workloads, trusted Docker daemon, private ACLs, and a fresh recorded pre-load
boundary check. Re-attest after updates. Stop on unexpected device, mount, checker,
seccomp, network or Landlock evidence. Obtain explicit residual risk decisions.

### Scope of verification

The focused backend runs passed 146 SQLite cases (22 skipped) and 166 cases on
disposable PostgreSQL (two live GPU cases skipped). These include the five
zero-write preflight denials and guarded migration check on PostgreSQL.
The 17 browser authorization regressions use test-only ephemeral keys, an
external temporary ledger and no real inference. The PostgreSQL HTTP case
uses a simulated adapter to exercise the signed scope, private PNG, session,
CSRF, replay protection and owner decision. The separate CPU container
walkthrough used Chrome over HTTPS, including failed and successful worker
attempts. The standalone runtime suite passed 24 tests with five skipped.
No test combined a real decision, signed operator launch, live driver and
browser. Revalidate on the final reviewed build. Treat these results as
regressions only, never as evidence of human consent or live GPU behavior.

### Browser-only handoff — illustrative, non-authorizing

**Scoped laptop MVP proposed for independent review.** The current verifier requires
both humans to authenticate the same exact launch. A narrower operating
policy for this laptop would review the fixed build, artifacts, host,
sandbox and synthetic scope once, then allow a single expiring owner-signed
launch inside that review. This reduces repeat coordination but removes
independent inspection of late-bound resources if the reviewer signs only a
build. A build attestation alone is therefore insufficient for this verifier.
For one demonstration, freeze the disposable resources first and have the
independent reviewer sign the complete one-use payload at build review,
then have the owner inspect and countersign it at launch. No new trust
mechanism, reusable grants, unsigned exceptions or self-approval. No person
or key has been provisioned by this document. Any change to authenticated
inputs needs a new decision. Discarding the ledger is never a retry procedure.

The **backend-only** procedure below remains a different scope. Never use its
`run` command or consent for the browser. Trust maps in `browser_approval.py`
start empty. This checkout cannot authorize anyone. No demo setting, normal
route, browser parameter or Stage 4B.1 fake harness selects the operator case.

1. The project owner must have documented authority over the test machine,
   data and residual risk. The other human must be formally designated for
   security review, independent of implementation and ownership, with practical
   experience in OCI supply chains, Windows/WSL kernel and GPU boundaries,
   cryptographic signing, PostgreSQL isolation and incident recovery. Verify
   employment/authority, separation, revocation status and unique directory IDs
   through the organizational directory and a live second channel using known
   contact details. Have each prove possession over a fresh challenge. Compare
   all 64 fingerprint digits with each person, record the verification and
   signed decisions in the controlled review system. Never rely on a key from
   the submitted envelope alone.
2. Each signer works in their own private signing environment. Prefer existing
   managed Ed25519 keys. Only the signer may create their own key if required.
   The following optional OpenSSL 3 commands are for that human only. Use
   separate protected locations, never the checkout, operator root or shared
   drive. Never send the private file, passphrase or device credential.

```powershell
# Illustrative only. Omit genpkey for an existing key. Never overwrite a key.
if (Test-Path -LiteralPath $privateKey) { throw 'Use existing key instead' }
openssl genpkey -algorithm ED25519 -aes-256-cbc -out $privateKey
# Both new and existing signers export only their public key.
openssl pkey -in $privateKey -pubout -out $publicPem
# On a trusted verifier with cryptography, outside the checkout
python -c "import sys,hashlib,pathlib; from cryptography.hazmat.primitives.serialization import load_pem_public_key; from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey; k=load_pem_public_key(pathlib.Path(sys.argv[1]).read_bytes()); assert isinstance(k, Ed25519PublicKey); b=k.public_bytes_raw(); print(b.hex(), hashlib.sha256(b).hexdigest())" $publicPem
```

3. First review the remediation commit against baseline
   `b34139cfe11ed30e7a8ce7ea98118eebbbde72c2` and verify CI for that exact
   commit. After independent acceptance of the evidence and identity checks,
   the anchor-only commit must have the remediation commit as its sole parent.
   Review both diffs separately. Verify CI on the final SHA and bind both
   signatures to that final SHA. Neither earlier commit authorizes a launch.
   An authorized maintainer on a clean reviewed branch installs only public
   SHA-256 fingerprints of raw 32-byte keys. In the editor set the single entry
   of REVIEWERS to the checked reviewer fingerprint mapped to their stable
   verified non-sensitive directory ID, and OWNERS to the separate owner fingerprint and ID.
   This repository is public. Use opaque IDs and keep the real identity
   mapping in the controlled review system. Never publish the envelope.
   No other code, backend-only map or artifact may change. Require independent
   diff review, protected branch review and green CI. For key rotation or
   revocation stop outstanding launches and repeat review on a new commit.

```powershell
# Illustrative only, for the future maintainer after identity verification
notepad.exe local_ai_linux\browser_approval.py
git diff -- local_ai_linux/browser_approval.py
git add -- local_ai_linux/browser_approval.py
git diff --cached --check
git diff --cached -- local_ai_linux/browser_approval.py
git commit --only -m "security: provision independently verified browser public anchors" -- local_ai_linux/browser_approval.py
git rev-parse HEAD
```

4. After remediation and clean checkout, follow **Obtaining and verifying the
   authorization**, steps 2–3 below for a fresh tmpfs cluster, protected ledger,
   ID and external root. Use a new random UUID in lowercase 32-hex form for
   each of approval_id, business_id, operator_id, plan_id and request_nonce.
   Record which human controls the disposable owner. Protect the ledger from
   other users, deletion and rollback. Use a freshly reviewed, trusted loopback
   TLS certificate with IP SAN 127.0.0.1 and its protected key, placed by the
   operator at `$root\https.pem` and `$root\https.key`. Do not ignore TLS
   warnings. Build offline from the reviewed lock in a clean environment without
   Vite overrides or local secrets. Verify the build independently before signing.

```powershell
# Illustrative only, at checkout root. $root is a fresh external absolute path.
$env:PYTHONPATH = "$PWD\backend;$PWD"
$py = "$PWD\backend\.venv\Scripts\python.exe"
New-Item -ItemType Directory -Path "$root\media"
npm.cmd --prefix frontend run build -- --outDir "$root\ui"
if ($LASTEXITCODE) { throw 'Build failed' }
& $py -B -m local_ai_linux.stage3e_run describe --root $root --postgres $containerId
& $py -B -m local_ai_linux.browser_run bindings --root $root
```

5. Prepare a plain external JSON payload using exactly these fields. All
   case-sensitive strings, fingerprints and digests must match. No additional
   or duplicate members. No BOM. Never sign placeholders. No signing data goes
   in the UI directory. Commit, image and profile cover the exact fixed bakery
   snapshot, protocol, model manifest and wheel lock. The current fixture uses
   the reviewed protocol's coffee cup category for “Coffee at the bakery”.
   Earlier pastry-box grants do not apply. Obtain a fresh signature for this
   exact build and scope. The worker requires loopback Ollama with an empty
   loaded-model list while it owns the exclusive GPU hold. The synthetic fixture
   uses one English square still, blue theme, no input media and one GPU
   attempt. The 512×512 frame receives the pinned typography and is returned
   to 512×512 before canonical PNG storage. No image retry or revision.
   Both signers must explicitly select the second case below to include a
   subsequent CPU-only MP4. Never append it to an existing signed request.

| Fields | Exact source or constraints |
| --- | --- |
| scope, cases, max_attempts | `stage4b-disposable-https-owner-only`, either `["one-english-square-draft"]` or `["one-english-square-draft","one-approved-source-square-video-10s-en-or-ar-EG"]`, integer 1 |
| approval_id, ledger_id | new ID matching the root suffix and existing protected ledger ID |
| commit, host_id, daemon_id, postgres_id, system_id, endpoint, root, root_id | exact strings from describe, exclude ledger_path |
| image, profile_digest | reviewed OCI ID including sha256 prefix, canonical profile hex without prefix |
| media_root, media_id, ui_sha256, certificate_sha256 | exact output of bindings |
| business_id, operator_id, plan_id, request_nonce | distinct reserved IDs from step 4 |
| campaign_id, origin | fresh integer 1 through 2147483647, `https://127.0.0.1:18443` |
| expires_at, wall_seconds | UTC YYYY-MM-DDTHH:MM:SSZ, integer 61–900 including 60 seconds cleanup reserve. Allow time for staging, login, the maximum 270-second attempt and review. |
| independent_reviewer, project_owner | Each object has exactly identity (trusted directory ID) and decision. Only the respective human can decide. Required literal values for execution are approved and accepted respectively. |

6. Each party must inspect all values and evidence, then independently produce
   and compare the SHA-256 of the identical domain-separated message.
   It is ASCII `marketpilot.browser.gpu.v1` followed by LF and the ASCII bytes
   of Python `json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`.
   The payload file and new output file must be external. Sign the bytes
   directly, without prehashing. Use distinct output names per signer.

```powershell
# Illustrative only, each signer on their own trusted signing system
& $py -B -m local_ai_linux.browser_run signing-bytes --payload $payload --out $message
if ($LASTEXITCODE) { throw 'Invalid signing input' }
Get-FileHash -Algorithm SHA256 -LiteralPath $message
openssl pkeyutl -sign -rawin -inkey $privateKey -in $message -out $signature
if ($LASTEXITCODE) { throw 'Signing failed' }
openssl pkeyutl -verify -rawin -pubin -inkey $publicPem -in $message -sigfile $signature
if ($LASTEXITCODE) { throw 'Signature mismatch' }
python -c "import sys,pathlib; print(pathlib.Path(sys.argv[1]).read_bytes().hex())" $signature
```

7. Deliver only the public key and signature via authenticated channels.
   The operator combines the unmodified payload and signatures into an
   external JSON envelope (maximum 8192 bytes) with exactly `payload` and
   `signatures`. The latter contains `independent_reviewer` and `project_owner`,
   each with exactly `public_key` (64 lowercase hex digits of raw key) and
   `signature` (128 lowercase hex digits). Preserve exact bytes after verification.
   Verify again against the same live cluster. Only after a genuine two-party
   decision and all remediations may the operator use the second command.

```powershell
# Illustrative only. BLOCKED in the present checkout.
& $py -B -m local_ai_linux.browser_run verify --review $reviewFile
if ($LASTEXITCODE) { throw 'Authorization denied' }
# Future independently authorized operator only
& $py -B -m local_ai_linux.browser_run run --review $reviewFile --model $verifiedModel
```

8. Enter a unique temporary owner passphrase at the operator console. The
   launcher burns the grant in the protected ledger before starting its bounded
   child. The child revalidates evidence before DDL, uses the guarded migration
   connection and serves only signed UI bytes plus the existing API on loopback.
   In a fresh isolated browser profile open the signed origin, log in as
   `owner@browser.example.test`, open Synthetic bakery coffee, use the seeded plan
   and select English, 1:1, no reference, then **Queue image** once.
   Stop if the UI offers simulated generation instead. The request nonce is server-side and
   separate from the UI idempotency key. Before container create the ledger
   binds the grant and signed nonce to the job, fence and runtime nonce.
   Inspect the authenticated PNG. The owner must explicitly approve or reject
   in the existing review UI. No automatic decision or publication. Image-only
   sessions end after that decision. Rejection ends the run in either scope.
   For the signed two-item scope only, after image approval choose Video,
   the same plan, 1:1, English or Egyptian Arabic, 10 seconds and the approved
   image as the reference. Queue once. The pinned FFmpeg worker receives no
   inference adapter. Verify the two scenes, play and seek into the second
   scene, and explicitly review the second draft before expiry. The operator
   console reports the pre-load filters, AppArmor flag, Landlock ABI,
   load and inference milliseconds, peak allocated/reserved bytes and
   container exit. Device usage is sampled at load, then before, during
   and after inference. The reported inference maximum can miss transients.
   Record only the private campaign window after login. Save the authenticated
   PNG and MP4 privately before the final decision. Exclude credentials,
   grant files and console paths. Record both owner decisions. The disposable schema is released after the last decision.
9. Expiry, failure, cancellation or a crash never refunds the launch. On
   uncertainty preserve the tmpfs cluster, ledger, media, staging and device
   holds. Reconcile using the exact daemon, nonce, fenced attempt and confirmed
   removal evidence from the recovery procedure. Do not restart the engine,
   reset the ledger, delete a hold or retry with that authorization. After
   verified clean completion retire only these disposable resources and browser
   profile under operator control. Protect all remaining private files.

## Reviewer record

Leave all approval fields blank until the independent reviewer and project
owner examine the exact candidate and record their separate decisions through
the review system. Browser maps in `browser_approval.py` and the separate
backend maps in `stage3e_approval.py` are empty in this candidate.
The launcher therefore rejects all live authorizations in this checkout.

| Independent reviewer entry | Recorded value |
| --- | --- |
| Reviewer identity | |
| Approval decision | |
| Approval date | |
| Signature | |
| Authorized scope | |
| Authenticated decision reference | |
| Project-owner identity | |
| Project-owner acceptance | |
| Project-owner decision date | |
| Project-owner signature | |

### Obtaining and verifying the authorization

1. Resolve the full-layer scan and driver findings with the independent
   reviewer. Have an authorized maintainer verify the reviewer's and project
   owner's existing public-key fingerprints through the review system. The
   maintainer can then add the two distinct SHA-256 fingerprints of the raw
   32-byte Ed25519 public keys and the authenticated identities to the respective
   trust maps in a reviewed commit. Sign only after that commit is fixed. Keep
   private keys in their existing signing systems.
2. Use an ordinary offline model directory verified against the pinned manifest.
   Prepare a fresh, dedicated PostgreSQL container named `marketpilot-stage3e-pg-`
   followed by a 32-character hex UUID. Set `org.marketpilot.stage3e.postgres`
   to that name. Use `TEST_POSTGRES_IMAGE` from `gpu_worker_adapter.py`, `--rm`,
   `--publish 127.0.0.1::5432`, and
   `--tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,size=256m`. Use synthetic
   credentials for `marketpilot_test` on `marketpilot_integration_test` and set
   `MARKETPILOT_TEST_DATABASE_URL` in this shell using the assigned port. Keep the
   Docker daemon and this tmpfs instance alive throughout review and execution.
3. Choose a fresh 32-character lowercase hex `approval_id`. Create an empty,
   ordinary directory outside the checkout named `marketpilot-stage3e-run-`
   followed by that ID. Protect this root and the external replay ledger with
   operating-system permissions. Initialize the replay ledger once, save its
   reported `ledger_id`, and use `describe` to obtain the live binding values.
   Never reset or roll back a ledger to reuse an approval. If it is missing or
   its identity changes, stop and obtain a fresh review after reconciliation.

```powershell
$env:PYTHONPATH = "$PWD\backend;$PWD"
.\backend\.venv\Scripts\python.exe -B -m local_ai_linux.stage3e_run init-ledger
.\backend\.venv\Scripts\python.exe -B -m local_ai_linux.stage3e_run describe --root $root --postgres $containerId
```

4. Prepare the external JSON object with `payload` and `signatures`. The payload
   has exactly `approval_id`, `scope`, `commit`, `image`, `profile_digest`,
   `host_id`, `daemon_id`, `postgres_id`, `system_id`, `endpoint`, `root`, `root_id`,
   `ledger_id`, `expires_at`, `cases`, `wall_seconds`, `independent_reviewer`, and
   `project_owner`. Use the exact stage scope, the live binding from `describe`,
   the pinned image and profile in this package, a UTC `YYYY-MM-DDTHH:MM:SSZ`
   expiry, and an integer wall budget from 61 to 900 seconds. `cases` is
   `['one-reviewed-draft']` or `['one-reviewed-draft', 'one-cancellation']` as a JSON
   array. Each role object has `identity` and `decision`. The reviewer decision
   must be `approved`, and the project-owner decision must be `accepted`.
5. Have both parties sign the same bytes using their respective existing
   Ed25519 signing systems. The signing message is
   `b"marketpilot.stage3e.approval.v1\n" + json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")`.
   Each entry in `signatures`, keyed by its role, has `public_key` and `signature`
   encoded as lowercase hex. Preserve the final envelope byte-for-byte outside
   the checkout. Record both decisions and their evidence in the review system.
6. Run `verify` from the checkout root. It validates both signatures, the live
   identity, and the unused ledger record. After explicit authorization, run
   the bounded launcher. It consumes the approval in a durable transaction
   before handing execution to pytest. An interrupted, failed, or timed-out
   launch burns that approval. A direct pytest invocation cannot start the cases.

```powershell
.\backend\.venv\Scripts\python.exe -B -m local_ai_linux.stage3e_run verify --review $reviewFile
.\backend\.venv\Scripts\python.exe -B -m local_ai_linux.stage3e_run run --review $reviewFile --model $verifiedModel
```
