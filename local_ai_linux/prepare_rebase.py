"""Prepare digest-pinned BuildKit contexts. No image execution, pulls or model files."""

from hashlib import sha256
import json
from pathlib import Path
import sys
import tarfile
from time import monotonic

from audit_layers import CheckedStream, GIB, MANIFEST, require


FAKE_MANIFEST = "940999fe71c4f398716cc077c6ad904227a037985d57a7e9b8ef11c6805afc04"
FAKE_IMAGE = "73eed53183379d02ac91ee09557bf27024408bd94a21a0a41258cb4af0525c73"
GPU_IMAGE = "0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0"


def layout(archive, root, expected):
    """Accept only a single reviewed platform export. Never extract tar paths."""
    require(archive.is_file() and archive.stat().st_size <= 5 * GIB)
    deadline = monotonic() + 300
    blobs = root / "blobs/sha256"
    blobs.mkdir(parents=True)
    with tarfile.open(archive, "r:") as source:
        require(len(source.getmembers()) < 64)

        def small(name, size):
            entry = source.getmember(name)
            require(entry.isfile() and entry.size <= size)
            return source.extractfile(entry).read(size)

        [descriptor] = json.loads(small("index.json", 65536))["manifests"]
        require(descriptor["digest"] == "sha256:" + expected)
        manifest = small("blobs/sha256/" + expected, 1024**2)
        require(sha256(manifest).hexdigest() == expected)
        document = json.loads(manifest)
        (blobs / expected).write_bytes(manifest)
        for blob in [document["config"], *document["layers"]]:
            digest = blob["digest"]
            entry = source.getmember("blobs/sha256/" + digest[7:])
            require(entry.isfile() and entry.size == blob["size"])
            reader = CheckedStream(source.extractfile(entry), entry.size, deadline)
            with (blobs / digest[7:]).open("xb") as output:
                while chunk := reader.read(1024**2):
                    output.write(chunk)
            reader.finish(digest)
        (root / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}', encoding="ascii")
        (root / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [descriptor]}), encoding="ascii")
        return document["layers"]


def prepare(directory, fake_archive, gpu_archive):
    # Keep the recipe's default pinned names. A private local tag cannot be
    # resolved by a registry, so map those two FROMs to verified OCI contexts.
    require(directory.is_absolute() and directory.resolve(strict=True) == directory)
    fake = layout(fake_archive, directory / "fake", FAKE_MANIFEST)
    gpu = layout(gpu_archive, directory / "gpu", MANIFEST)
    require(len(fake) == 8 and fake == gpu[:8])
    recipe = Path(__file__).with_name("Dockerfile.stage4b3").read_text(encoding="ascii")
    for name, digest in (("fake", FAKE_IMAGE), ("gpu", GPU_IMAGE)):
        pin = f"FROM marketpilot-stage3c-{name}@sha256:{digest} AS "
        require(recipe.count(pin) == 1)
        recipe = recipe.replace(pin, f"FROM source{name} AS ")
    with (directory / "Dockerfile").open("x", encoding="ascii", newline="\n") as out:
        out.write(recipe)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
