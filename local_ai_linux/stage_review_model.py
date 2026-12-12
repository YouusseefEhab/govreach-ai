"""Verify the pinned model from local cache bytes and optionally stage an ordinary copy."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
from stat import FILE_ATTRIBUTE_REPARSE_POINT
from tempfile import gettempdir, mkdtemp

if __package__:
    from .bundle import HERE, _file_hash, _json, _regular, verify_model
else:
    from bundle import HERE, _file_hash, _json, _regular, verify_model


MANIFEST_HASH = "999f1489ec3e42ce17d4217161b2dbf9f26c7169b632a7470cfdff0858a98038"
LEGACY_CACHE_NAME = "models--runwayml--stable-diffusion-v1-5"


class ModelUnavailable(ValueError):
    pass


class UntrustedModel(ValueError):
    pass


def _ordinary_directory(path):
    if not path.is_absolute() or any(not _regular(parent, directory=True) for parent in (path, *path.parents)):
        raise UntrustedModel("Expected an ordinary absolute directory")


def _snapshot(hub, manifest):
    try:
        _ordinary_directory(hub)
    except FileNotFoundError:
        raise ModelUnavailable("Hugging Face cache directory is absent") from None
    for name in ("models--" + manifest["repository"].replace("/", "--"), LEGACY_CACHE_NAME):
        root = hub / name
        snapshot = root / "snapshots" / manifest["revision"]
        try:
            _ordinary_directory(snapshot)
        except FileNotFoundError:
            continue
        return snapshot, (root / "blobs", hub / "blobs")
    raise ModelUnavailable("Pinned snapshot is absent under both known cache names")


def _cache_file(snapshot, blob_roots, name, expected):
    logical = snapshot / name
    try:
        _ordinary_directory(logical.parent)
        attributes = getattr(logical.lstat(), "st_file_attributes", 0)
        linked = logical.is_symlink()
        if not linked and attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            raise UntrustedModel(f"Unsupported cache reparse point for {name}")
        target = logical.resolve(strict=True)
        allowed = blob_roots if linked else (snapshot,)
        if not any(target.is_relative_to(root) for root in allowed):
            raise UntrustedModel(f"Cache link leaves the allowed blob directories for {name}")
        _ordinary_directory(target.parent)
        if _file_hash(target) != expected:
            raise UntrustedModel(f"Pinned SHA-256 differs for {name}")
    except FileNotFoundError:
        raise UntrustedModel(f"Artifact missing or cache link dangling for {name}") from None
    return target


def verify_cached_model(hub, *, stage=False):
    raw = _json(HERE / "model_manifest.json")
    if sha256(raw).hexdigest() != MANIFEST_HASH:
        raise UntrustedModel("Committed model manifest differs from the review pin")
    manifest = json.loads(raw)
    snapshot, blob_roots = _snapshot(hub, manifest)
    verified = {name: _cache_file(snapshot, blob_roots, name, expected) for name, expected in manifest["files"].items()}
    index = json.loads(_json(verified["model_index.json"]))
    if (index.get("_class_name") != "StableDiffusionPipeline"
            or index.get("safety_checker") != ["stable_diffusion", "StableDiffusionSafetyChecker"]):
        raise UntrustedModel("Verified index must declare the expected pipeline and checker")

    report = {"snapshot": str(snapshot), "manifest_sha256": MANIFEST_HASH, "verified_files": len(verified),
              "verified_bytes": sum(path.stat().st_size for path in verified.values())}
    if stage:
        parent = Path(gettempdir()).resolve(strict=True)
        _ordinary_directory(parent)
        if parent.is_relative_to(HERE.parent):
            raise UntrustedModel("Model staging must be outside the repository")
        destination = Path(mkdtemp(prefix="marketpilot-stage3e-review-model-", dir=parent))
        try:
            for name, source in verified.items():
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target, follow_symlinks=False)
            verify_model(destination)
        except BaseException:
            if destination.parent == parent and destination.resolve(strict=True) == destination and _regular(destination, directory=True):
                shutil.rmtree(destination)
            raise
        report["staged_model"] = str(destination)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hub", type=Path, default=Path.home() / ".cache/huggingface/hub")
    parser.add_argument("--stage", action="store_true", help="create and validate a disposable ordinary model copy")
    args = parser.parse_args()
    try:
        print(json.dumps({"status": "verified", **verify_cached_model(args.hub, stage=args.stage)}))
    except ModelUnavailable as error:
        print(json.dumps({"status": "unavailable", "reason": str(error)}))
        return 2
    except ValueError as error:
        print(json.dumps({"status": "untrusted", "reason": str(error)}))
        return 3
    except OSError:
        print(json.dumps({"status": "io_error", "reason": "Could not read or stage the pinned artifacts"}))
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
