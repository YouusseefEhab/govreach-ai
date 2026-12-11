"""Fail closed on an unapproved wheelhouse or an altered offline model."""

from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG
import sys
from urllib.parse import unquote, urlsplit


HERE = Path(__file__).resolve().parent
CUDA = {"torch": "2.14.1+cu126", "torchvision": "0.29.1+cu126"}
REQUIRED = set(CUDA) | {"accelerate", "diffusers", "filelock", "huggingface-hub", "pillow", "safetensors",
                        "setuptools", "transformers"}
FLOORS = {"filelock": (4, 3, 0), "setuptools": (84, 1, 0)}
DIGEST = re.compile(r"[0-9a-f]{64}")


def _regular(path, directory=False):
    info = path.lstat()
    kind = S_ISDIR if directory else S_ISREG
    return kind(info.st_mode) and not getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT


def _file_hash(path):
    if not _regular(path):
        raise ValueError("Artifact must be a regular file")
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _json(path, limit=128 * 1024):
    if not _regular(path):
        raise ValueError("Expected a regular manifest file")
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Manifest exceeds its size limit")
    return data


def verify_model(root):
    if not root.is_absolute() or any(not _regular(path, directory=True) for path in (root, *root.parents)):
        raise ValueError("Expected an absolute, ordinary model directory")
    manifest = json.loads(_json(HERE / "model_manifest.json"))
    files = manifest["files"]
    directories = {Path(name).parent.as_posix() for name in files}

    def fail(error):
        raise error

    found = set()
    for directory, folders, filenames in root.walk(on_error=fail):
        for name in folders:
            path = directory / name
            if path.relative_to(root).as_posix() not in directories or not _regular(path, directory=True):
                raise ValueError("Unexpected directory in the model bundle")
        for name in filenames:
            path = directory / name
            key = path.relative_to(root).as_posix()
            if key not in files or _file_hash(path) != files[key]:
                raise ValueError("Model artifact is unexpected or its digest differs")
            found.add(key)
    if found != set(files):
        raise ValueError("Model artifacts are missing")
    index = json.loads(_json(root / "model_index.json"))
    if (index.get("_class_name") != "StableDiffusionPipeline" or index.get("safety_checker") !=
            ["stable_diffusion", "StableDiffusionSafetyChecker"]):
        raise ValueError("The reviewed model must declare its safety checker")


def verify_wheels(root, approved_digest):
    if not re.fullmatch(DIGEST, approved_digest):
        raise ValueError("An independently approved lock SHA-256 is required")
    raw = _json(root / "linux-amd64-cu126.lock.json")
    if sha256(raw).hexdigest() != approved_digest:
        raise ValueError("Wheel lock digest differs from the approved value")
    lock = json.loads(raw)
    if set(lock) != {"schema", "target", "packages"} or lock["schema"] != 1 or lock["target"] != "linux-amd64-cp312-cu126":
        raise ValueError("Unrecognized Linux wheel lock")
    packages = lock["packages"]
    if not isinstance(packages, dict) or not REQUIRED <= packages.keys() or len(packages) > 128:
        raise ValueError("Required locked packages are missing")
    wheels, requirements = set(), []
    names = {path.name for path in root.iterdir()}
    for name, entry in sorted(packages.items()):
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or set(entry) != {"version", "wheel", "sha256", "source", "url"}:
            raise ValueError("Unexpected wheel lock entry")
        version, wheel, digest, source = (entry[key] for key in ("version", "wheel", "sha256", "source"))
        if (not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+(?:\+cu126)?", version) or not re.fullmatch(DIGEST, digest)
                or not re.fullmatch(r"[a-zA-Z0-9_.+-]+\.whl", wheel) or wheel not in names or wheel in wheels
                or not wheel.lower().startswith(f"{name.replace('-', '_')}-{version}-")):
            raise ValueError("Unexpected wheel name, version or hash")
        url = urlsplit(entry["url"])
        hosts = {"download.pytorch.org", "download-r2.pytorch.org"} if name in CUDA else {"files.pythonhosted.org"}
        if (url.scheme != "https" or url.netloc not in hosts or url.query or url.fragment
                or unquote(url.path.rsplit("/", 1)[-1]) != wheel or (name in CUDA and not url.path.startswith("/whl/cu126/"))):
            raise ValueError("Unexpected upstream wheel origin")
        if name in CUDA:
            if (version != CUDA[name] or source != "pytorch-cu126" or "-cp312-" not in wheel
                    or "linux" not in wheel or not wheel.endswith("x86_64.whl")):
                raise ValueError("CUDA wheel differs from the supported upstream build")
        elif source != "pypi" or "+" in version:
            raise ValueError("Unexpected wheel provenance")
        if name in FLOORS and tuple(map(int, version.split("."))) < FLOORS[name]:
            raise ValueError("The wheel version is below the minimum audited floor")
        if _file_hash(root / wheel) != digest:
            raise ValueError("Wheel digest verification failed")
        wheels.add(wheel)
        requirements.append(f"{name}=={version} --hash=sha256:{digest}")
    if names != wheels | {"linux-amd64-cu126.lock.json"}:
        raise ValueError("The wheelhouse has unapproved files")
    return "\n".join(requirements) + "\n"


if __name__ == "__main__":
    if sha256(_json(HERE / "linux-amd64-cu126.lock.json")).hexdigest() != sys.argv[2]:
        raise SystemExit("Supply the independent approval digest for the checked-in Linux wheel lock")
    Path("/tmp/locked-wheels.txt").write_text(verify_wheels(Path(sys.argv[1]), sys.argv[2]), encoding="ascii")
