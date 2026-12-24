"""Temporary CPython 3.12 x64 Pillow backport. Build offline from hash-checked inputs.

Preserve the upstream version for scanners. Only _imagingmath, the wheel build
tag and its RECORD change. Retire when the official fixed wheels are available.
"""
import argparse
from base64 import urlsafe_b64encode
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile, ZipInfo

PYTHON = "python@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217"
SOURCE = ("ce/a4/9cc30690a394a8305e8be4c9036aa16d0dfddadd09079860b582f562496d/pillow-13.0.0.tar.gz",
          "cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510")
ZIG = ("9d/ef/494f128ea7ec3345850bbd75d2cb7b987006fb5601c37543e8fa83e5e3d4/"
       "ziglang-0.14.1-py3-none-manylinux_2_12_x86_64.manylinux2010_x86_64.musllinux_1_1_x86_64.whl",
       "6eb9d4d759b292c83810dbee2e9e8e3fbfbf01d864e6e9811bae711fd74e1c2f")
WINDOWS = ("ff/cd/73a79ecdc822076002eb24b5e1e4a530b0bb5310fcb6d239abbec877110b/"
           "pillow-13.0.0-cp312-cp312-win_amd64.whl",
           "ff3fe9eb621fbb9db4c4be33ab946f6bac5f98ab50ca8d3260503653656c961b")
LINUX = ("e6/99/fdf65cc539e266ab93546c261bdf98411fe165c6e4e13f9dbf597097192b/"
         "pillow-13.0.0-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
         "42d63be3af4f9b951b199b0a9d23365d37ab14687e6d77b74940432c8515c4ca")
# Exact hunk from python-pillow/Pillow f1d7ae17507a9131ee5f7599dd045a6ef4d40e08
# src/_imagingmath.c. Pillow's license and copyright remain in the wheel.
FIX = rb"""/* Handle potential overflow of INT32_MIN / -1 */
#define DIV_I(type, v1, v2) \
    ((v2) == 0) ? 0 : ((v2) == -1 && (v1) == INT32_MIN) ? INT32_MIN : (v1) / (v2)
#define DIV_F(type, v1, v2) ((v2) == 0.0F) ? 0.0F : (v1) / (v2)

#define MOD_I(type, v1, v2) ((v2) == 0 || (v2) == -1) ? 0 : (v1) % (v2)
#define MOD_F(type, v1, v2) ((v2) == 0.0F) ? 0.0F : fmod((v1), (v2))

"""
BUILD = "1mpf1d7ae1"
DIST = "pillow-13.0.0.dist-info/"
NATIVE = {
    "windows": "2f4bf33b102a044e9ac232cf374317215d86c1ea90e8614ddf33dc00b50936a3",
    "linux": "ddc5fcb149b5da6a3d85761e026df23f079a0258b3fdbeadd3d2b50c82da610d",
}
WHEELS = {
    "windows": "159803db7910d081132da1abf9feb8fa2b6fed8012eedf0659c0d063457d9873",
    "linux": "2aafa1016a6652f0a68d6e5a49ccc2e86c799bc874394e5bd40ad5eee0b75379",
}


def checked(data, expected):
    if sha256(data).hexdigest() != expected:
        raise ValueError("Unexpected artifact SHA-256")
    return data


def verify_installed():
    """Check the exact module before importing native code or consuming a grant."""
    from importlib.metadata import distribution
    from importlib.util import find_spec

    target = {"win32": "windows", "linux": "linux"}[sys.platform]
    dist = distribution("Pillow")
    if dist.version != "13.0.0" or "Build: " + BUILD not in dist.read_text("WHEEL").splitlines():
        raise ValueError("Expected the reviewed Pillow backport")
    path = Path(find_spec("PIL._imagingmath").origin)
    if path.is_symlink() or path.resolve() != dist.locate_file("PIL/" + path.name).resolve():
        raise ValueError("Unexpected Pillow import location")
    checked(path.read_bytes(), NATIVE[target])


def artifact(root, pin):
    url, digest = pin
    path = root / Path(url).name
    if not path.exists():
        with urlopen("https://files.pythonhosted.org/packages/" + url, timeout=120) as response:
            data = checked(response.read(90_000_000), digest)
        with path.open("xb") as stream:
            stream.write(data)
    return checked(path.read_bytes(), digest)


def sources(root):
    with tarfile.open(fileobj=BytesIO(artifact(root, SOURCE)), mode="r:gz") as archive:
        prefix = "pillow-13.0.0/src/"
        data = archive.extractfile(prefix + "_imagingmath.c").read()
        files = {m.name.removeprefix(prefix): archive.extractfile(m).read() for m in archive
                 if m.name.startswith(prefix + "libImaging/") and m.name.endswith(".h")}
    src = data[:data.index(b"#define DIV_I")] + FIX + data[data.index(b"static int\npowi"):]
    files["_imagingmath.c"] = checked(src, "d697d3af7939a965bd9d1d8778b4e5a65d9393cbaa9b74f8146e1f6a3de7d1dc")
    return files


def windows(files, name):
    if os.name != "nt" or sys.version_info[:3] != (3, 12, 10):
        raise RuntimeError("Use the reviewed Windows CPython 3.12.10 environment")
    program = Path(os.environ["ProgramFiles(x86)"])
    where = program / "Microsoft Visual Studio/Installer/vswhere.exe"
    vs = subprocess.check_output([where, "-products", "*", "-requires",
                                  "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                                  "-latest", "-property", "installationPath"], text=True).strip()
    vc = Path(vs) / "VC/Tools/MSVC/14.50.35717"
    kit = program / "Windows Kits/10"
    sdk = "10.0.26100.0"
    py = Path(sys.base_prefix)
    includes = [py / "include", vc / "include", *(kit / "Include" / sdk / x for x in ("ucrt", "shared", "um"))]
    libs = [py / "libs", vc / "lib/x64", *(kit / "Lib" / sdk / x / "x64" for x in ("ucrt", "um"))]
    with tempfile.TemporaryDirectory() as tmp:
        for path, data in files.items():
            dest = Path(tmp) / path
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(data)
        compiler = vc / "bin/Hostx64/x64"
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP")}
        env["PATH"] = str(compiler) + os.pathsep + str(Path(env["SYSTEMROOT"]) / "System32")
        subprocess.run([compiler / "cl.exe", "/nologo", "/O2", "/MD", "/LD", "/std:c11", "/guard:cf",
                        *("/I" + str(p) for p in includes), "_imagingmath.c", "/link", "/Brepro",
                        "/GUARD:CF", "/OUT:" + name, *("/LIBPATH:" + str(p) for p in libs)],
                       env=env, cwd=tmp, check=True, timeout=60)
        return (Path(tmp) / name).read_bytes()


COMPILE = """
import sys, io, zipfile, pathlib, subprocess
with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as z:
    z.extractall()
with zipfile.ZipFile("zig.whl") as z:
    z.extractall()
pathlib.Path("ziglang/zig").chmod(0o700)
subprocess.run(["./ziglang/zig", "cc", "-target", "x86_64-linux-gnu.2.27", "-shared", "-fPIC",
                "-O2", "-fwrapv", "-D_FORTIFY_SOURCE=2", "-fstack-protector-strong", "-s",
                "-I/usr/local/include/python3.12", "_imagingmath.c", "-o", "fixed.so"],
                stdout=sys.stderr, check=True, timeout=105)
sys.stdout.buffer.write(pathlib.Path("fixed.so").read_bytes())
"""


def linux(files, root):
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
        z.writestr("zig.whl", artifact(root, ZIG))
    # No host mounts, privileges, GPU, network or persistent build cache.
    return subprocess.check_output([
        "docker", "run", "--rm", "-i", "--runtime=runc", "--network=none", "--user=65532:65532",
        "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=96",
        "--memory=2g", "--memory-swap=2g", "--cpus=2", "--tmpfs=/tmp:rw,exec,nosuid,nodev,size=1400m",
        "-w", "/tmp", "-e", "HOME=/tmp", PYTHON, "python", "-IB", "-c", COMPILE,
    ], input=stream.getvalue(), timeout=155)


def wheel(root, target):
    pin = WINDOWS if target == "windows" else LINUX
    with ZipFile(BytesIO(artifact(root, pin))) as archive:
        entries = {n: archive.read(n) for n in archive.namelist() if not n.endswith("/")}
    module, = (p for p in entries if p.startswith("PIL/_imagingmath.") and p.endswith((".so", ".pyd")))
    files = sources(root)
    data = windows(files, Path(module).name) if target == "windows" else linux(files, root)
    print(module, sha256(data).hexdigest(), flush=True)
    entries[module] = checked(data, NATIVE[target])
    entries[DIST + "WHEEL"] = entries[DIST + "WHEEL"].rstrip() + b"\nBuild: " + BUILD.encode() + b"\n"
    record = DIST + "RECORD"
    del entries[record]
    rows = []
    for path, blob in sorted(entries.items()):
        digest = urlsafe_b64encode(sha256(blob).digest()).rstrip(b"=").decode()
        rows.append(f"{path},sha256={digest},{len(blob)}\n")
    entries[record] = ("".join(rows) + record + ",,\n").encode()
    out = root / Path(pin[0]).name.replace("-cp312-", f"-{BUILD}-cp312-", 1)
    buffer = BytesIO()
    with ZipFile(buffer, "w") as z:
        for path, blob in sorted(entries.items()):
            info = ZipInfo(path)
            info.create_system = 0  # Identical ZIP headers on Windows and Linux builders.
            z.writestr(info, blob)
    print(out.name, sha256(buffer.getvalue()).hexdigest())
    checked(buffer.getvalue(), WHEELS[target])
    if out.exists() and out.read_bytes() != buffer.getvalue():
        raise ValueError("Build differs from previous output")
    if not out.exists():
        with out.open("xb") as f:
            f.write(buffer.getvalue())
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("windows", "linux"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--install", action="store_true", help="Install only into the current backend environment")
    args = parser.parse_args()
    args.directory.mkdir(exist_ok=True)
    built = wheel(args.directory, args.platform)
    if args.install:
        if sys.version_info[:2] != (3, 12) or (os.name == "nt") != (args.platform == "windows"):
            raise SystemExit("Incompatible interpreter")
        subprocess.run([sys.executable, "-Im", "pip", "install", "--no-index", "--no-deps",
                        "--force-reinstall", str(built.resolve())], check=True, timeout=60)
        verify_installed()
