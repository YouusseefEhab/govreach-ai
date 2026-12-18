"""Offline inventory of the pinned Linux AMD64 archive. Never run image code."""

import gzip
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import sys
import tarfile
from time import monotonic


MANIFEST = "712adfbf1526bcc0e63656d9955ab719e009bd909fdc6dfb0f541706a7324251"
CONFIG = "fc911e3b5ec4e5519be0b8830e041e1385ad4f1c97e0458927ee567294f9e43d"
# A Docker platform export has the child manifest, not the multi-platform
# index. Check the engine index and ordered diff IDs separately at export.
PINS = {
    MANIFEST: (CONFIG, 10, "sha256:0b14f641a5e0579d7e2ed1a28c2ab1fda4e47be3c64242d2c8576743808522b0"),
    "a444d3195d644dc244acc44285991f4e87bbd86c73bd85308520e950c74aced4": (
        "fabfc501d9395ffcf349dd44f6f77e418cce43957bfa74cf5030500b50f0385b", 4,
        "sha256:903e3579041eca57725088239686dda703d0adeaa5db29fa32bee81bca5dcb68",
    ),
}
GIB = 1024 ** 3


def require(ok):
    if not ok:
        raise ValueError("Unexpected archive identity, path or resource limit")


class CheckedStream:
    def __init__(self, source, limit, deadline):
        self.source, self.limit, self.deadline = source, limit, deadline
        self.digest = sha256()
        self.size = 0

    def read(self, size):
        require(0 <= size <= 4 * 1024**2 and monotonic() < self.deadline)
        chunk = self.source.read(size)
        self.size += len(chunk)
        require(self.size <= self.limit)
        self.digest.update(chunk)
        return chunk

    def finish(self, expected):
        while self.read(1024**2):
            pass
        require("sha256:" + self.digest.hexdigest() == expected)


def inventory(archive, destination):
    deadline = monotonic() + 900
    require(archive.stat().st_size <= 5 * GIB)
    destination.mkdir(mode=0o700)
    records, layers = [], []
    total = 0
    with tarfile.open(archive, "r:") as outer:
        def blob(digest):
            item = outer.getmember("blobs/sha256/" + digest.removeprefix("sha256:"))
            require(item.isfile())
            return outer.extractfile(item)

        def document(digest):
            data = blob(digest).read(1024**2)
            require(sha256(data).hexdigest() == digest)
            return json.loads(data)

        require(len(outer.getmembers()) < 64)
        [platform] = json.loads(outer.extractfile("index.json").read(65536))["manifests"]
        selected = platform["digest"].removeprefix("sha256:")
        require(selected in PINS and platform["digest"] == "sha256:" + selected)
        config_digest, count, _ = PINS[selected]
        manifest = document(selected)
        require(manifest["config"]["digest"] == "sha256:" + config_digest)
        config = document(config_digest)
        require((config["os"], config["architecture"]) == ("linux", "amd64"))
        require(len(manifest["layers"]) == count)
        for number, (layer, diff) in enumerate(zip(manifest["layers"], config["rootfs"]["diff_ids"], strict=True)):
            require(layer["mediaType"] == "application/vnd.oci.image.layer.v1.tar+gzip")
            # Do not even parse a layer until it matches the pinned manifest.
            checked = CheckedStream(blob(layer["digest"]), layer["size"], deadline)
            checked.finish(layer["digest"])
            require(checked.size == layer["size"])
            source = CheckedStream(blob(layer["digest"]), layer["size"], deadline)
            stream = CheckedStream(gzip.GzipFile(fileobj=source), min(10 * GIB, 12 * GIB - total), deadline)
            with tarfile.open(fileobj=stream, mode="r|", bufsize=256 * 1024) as tar:
                for member in tar:
                    p = PurePosixPath(member.name)
                    require(not p.is_absolute() and ".." not in p.parts and len(records) < 200_000
                            and member.size < 2 * GIB and not member.sparse)
                    entry = dict(layer=number, path=str(p), size=member.size, kind=member.type.decode("ascii"))
                    records.append(entry)
                    if not member.isfile():
                        if member.linkname:
                            entry["link"] = member.linkname
                        continue
                    # Keep all regular bytes. Never materialize links, device nodes or ambiguous paths.
                    safe = all(part.isascii() and not part.endswith((".", " ")) and not PureWindowsPath(part).is_reserved()
                               and not any(c in part for c in '\\:<>?"*|') for part in p.parts)
                    out = destination / "files" / str(number) / p
                    if not safe or len(str(out)) > 235 or out.exists():
                        out = destination / "other" / str(len(records))
                        entry["renamed"] = out.name
                    out.parent.mkdir(parents=True, exist_ok=True)
                    require(out.parent.resolve().is_relative_to(destination.resolve()))
                    digest = sha256()
                    with tar.extractfile(member) as body, out.open("xb") as target:
                        while chunk := body.read(1024**2):
                            if not target.tell() and chunk.startswith(b"\x7fELF"):
                                entry["elf"] = True
                            digest.update(chunk)
                            target.write(chunk)
                    entry["sha256"] = digest.hexdigest()
            stream.finish(diff)
            source.finish(layer["digest"])
            require(source.size == layer["size"])
            total += stream.size
            layers.append(dict(digest=layer["digest"], size=source.size, diff_id=diff, expanded=stream.size))
            print("verified layer", number, stream.size, flush=True)
    (destination / "inventory.json").write_text(json.dumps(dict(manifest=selected, config=config_digest, layers=layers,
                                                            entries=records), separators=(",", ":")), encoding="utf8")


if __name__ == "__main__":
    inventory(Path(sys.argv[1]), Path(sys.argv[2]))
