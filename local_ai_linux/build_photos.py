"""Build a pinned photo and Pillow backport layer on top of the locally verified SD 1.5 image. Never run it."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from uuid import uuid4
from zipfile import ZipFile

from backend.scripts.pillow_backport import BUILD, DIST, LINUX, WHEELS, checked


HERE = Path(__file__).resolve().parent
BASE = "sha256:903e3579041eca57725088239686dda703d0adeaa5db29fa32bee81bca5dcb68"
FILES = (HERE / "protocol.py", HERE / "runtime.py", HERE.parent / "backend/app/product_photos.py")


def sources(directory):
    path = directory / Path(LINUX[0]).name.replace("-cp312-", f"-{BUILD}-cp312-", 1)
    files = {"opt/marketpilot/" + p.name: p.read_bytes().replace(b"\\r\\n", b"\\n") for p in FILES}
    with ZipFile(BytesIO(checked(path.read_bytes(), WHEELS["linux"]))) as z:
        for name in ("PIL/_imagingmath.cpython-312-x86_64-linux-gnu.so", DIST + "WHEEL", DIST + "RECORD"):
            files["opt/dependencies/" + name] = z.read(name)
    return files


def image_config(image):
    [spec] = json.loads(subprocess.check_output(["docker", "image", "inspect", image], timeout=20))
    if spec["Id"] != image or (spec["Os"], spec["Architecture"]) != ("linux", "amd64"):
        raise ValueError("Unexpected image")
    return spec


def verify(image, directory):
    base, candidate = image_config(BASE), image_config(image)
    if (candidate["RootFS"]["Layers"][:-1] != base["RootFS"]["Layers"]
            or candidate["Config"] != base["Config"]):
        raise ValueError("Expected one code layer with identical container settings")
    # Create but never start a disposable filesystem view. Extract only the
    # three source files and three changed wheel files. No GPU, host mounts, model access or inference.
    if candidate["Config"].get("Volumes"):
        raise ValueError("Unexpected volumes")
    ident = subprocess.check_output([
        "docker", "create", "--pull=never", "--network=none", "--runtime=runc",
        "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--env", "NVIDIA_VISIBLE_DEVICES=void", image,
    ], timeout=20, text=True).strip()
    if not re.fullmatch("[a-f0-9]{64}", ident):
        raise ValueError("Invalid inspection container")
    try:
        print("Image", image)
        print("Layer", candidate["RootFS"]["Layers"][-1])
        with tempfile.TemporaryDirectory() as temp:
            for path, data in sources(directory).items():
                dest = Path(temp) / Path(path).name
                subprocess.run(["docker", "cp", ident + ":/" + path, str(dest)],
                               timeout=20, check=True)
                if dest.is_symlink() or dest.read_bytes() != data:
                    raise ValueError("Source mismatch")
                print(path, sha256(data).hexdigest())
    finally:
        subprocess.run(["docker", "rm", ident], stdout=subprocess.DEVNULL, timeout=20, check=True)


def build(directory):
    # Docker Desktop resolves digest-only FROM remotely. Resolve its local tag
    # from the pinned ID and verify both the parent layers and runtime config.
    tag, = [t for t in image_config(BASE)["RepoTags"] if t.startswith("marketpilot-stage4b3-gpu:candidate-")]
    instructions = (f"FROM {tag}\n"
                    "COPY opt/ /opt/\n")
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for path, data in {"Dockerfile": instructions.encode(), **sources(directory)}.items():
            info = tarfile.TarInfo(path)
            info.size = len(data)
            archive.addfile(info, BytesIO(data))
    with tempfile.TemporaryDirectory() as temp:
        identity = Path(temp) / "image"
        subprocess.run(["docker", "build", "--network=none", "--pull=false", "--provenance=false",
                        "--build-arg", "SOURCE_DATE_EPOCH=1", "--iidfile", str(identity),
                        "-t", f"marketpilot-product-photo:candidate-{uuid4().hex}", "-"],
                       input=stream.getvalue(), timeout=180, check=True)
        verify(identity.read_text().strip(), directory)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify")
    args = parser.parse_args()
    if args.verify:
        verify(args.verify, args.directory)
    else:
        build(args.directory)
