"""Inventory the final image's installed package metadata without exporting its CUDA layers."""

import argparse
from base64 import b64decode
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode
from uuid import uuid4

from bundle import DIGEST
from supervisor import Docker, _flags


SYSTEM_FILES = {"etc/os-release", "var/lib/dpkg/status"}
PYTHON_ROOTS = (PurePosixPath("opt/dependencies"), PurePosixPath("usr/local/lib/python3.12/site-packages"))
METADATA_FILES = {"METADATA", "WHEEL", "INSTALLER", "RECORD"}
MAX_INVENTORY = 16 * 1024**2

COLLECT = """
from base64 import b64encode
import json
from pathlib import Path
files = [Path('/etc/os-release'), Path('/var/lib/dpkg/status')]
for root in (Path('/opt/dependencies'), Path('/usr/local/lib/python3.12/site-packages')):
    for package in root.glob('*.dist-info'):
        for name in ('METADATA', 'WHEEL', 'INSTALLER', 'RECORD'):
            entry = package / name
            if entry.is_file():
                files.append(entry)
if sum(path.stat().st_size for path in files) > 12 * 1024**2:
    raise RuntimeError('Installed package metadata exceeds the inventory limit')
print(json.dumps({str(path).lstrip('/'): b64encode(path.read_bytes()).decode('ascii') for path in files}))
"""


def allowed_path(name):
    path = PurePosixPath(name)
    if name in SYSTEM_FILES:
        return True
    if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
        return False
    return (path.name in METADATA_FILES
            and re.fullmatch(r"[A-Za-z0-9_]+-[0-9][A-Za-z0-9_.+-]*\.dist-info", path.parent.name) is not None
            and path.parent.parent in PYTHON_ROOTS)


def add_debian_inventory(document, status, os_release):
    os_fields = dict(line.partition("=")[::2] for line in os_release.splitlines() if "=" in line)
    if os_fields.get("ID") != "debian" or os_fields.get("VERSION_CODENAME") != "trixie":
        raise ValueError("Unexpected distribution in the final image")
    os_version = os_fields["VERSION_ID"].strip('"')
    distro = {"os_distro": "trixie", "os_name": "debian", "os_version": os_version}
    records = {}
    for paragraph in status.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines() if line and not line[0].isspace() and ": " in line)
        if fields.get("Status") == "install ok installed":
            records[fields["Package"]] = fields
    if not {"libc6", "libssl3t64", "perl-base"} <= records.keys():
        raise ValueError("The final image's installed Debian package list is incomplete")

    packages = {}
    relationships = document.setdefault("relationships", [])

    def package(name, version, qualifiers):
        locator = f"pkg:deb/debian/{quote(name, safe='')}@{quote(version, safe='')}?{urlencode(sorted(qualifiers.items()))}"
        if locator not in packages:
            packages[locator] = {
                "SPDXID": f"SPDXRef-MarketPilotDebian-{len(packages) + 1}", "name": name, "versionInfo": version,
                "downloadLocation": "NOASSERTION", "filesAnalyzed": False,
                "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl", "referenceLocator": locator}],
            }
        return packages[locator]["SPDXID"]

    for name, fields in records.items():
        version = fields["Version"]
        source = re.fullmatch(r"([a-z0-9+.-]+)(?: \(([^)]+)\))?", fields.get("Source", name))
        if source is None:
            raise ValueError("Unrecognized Debian source package record")
        binary = package(name, version, {**distro, "arch": fields["Architecture"]})
        source_name, source_version = source.groups()
        if source_name != name or (source_version and source_version != version):
            origin = package(source_name, source_version or version, distro)
            relationships.append({"spdxElementId": binary, "relationshipType": "GENERATED_FROM", "relatedSpdxElement": origin})
    document["packages"].extend(packages.values())
    return len(records)


def audit(docker, image, folder):
    if not image.startswith("sha256:") or not DIGEST.fullmatch(image[7:]):
        raise ValueError("Supply the exact final local image ID")
    [info] = docker._json("image", "inspect", image)
    labels = info["Config"]["Labels"]
    if (info["Id"] != image or labels.get("org.marketpilot.stage3b.profile") != "gpu"
            or labels.get("org.marketpilot.stage3b.boundary") != "stage3c-landlock"):
        raise ValueError("Supply the standalone Stage 3C GPU image")

    name = "marketpilot-stage3c-inventory-" + uuid4().hex
    command = [*docker.command, "run", "--rm", "--name", name, *_flags(False),
               "--entrypoint=/usr/local/bin/python", image, "-IB", "-c", COLLECT]
    result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL,
                            timeout=45, check=True, env=docker.environment)
    if len(result.stdout) > MAX_INVENTORY:
        raise ValueError("Excess package metadata")
    inventory = json.loads(result.stdout)
    if not SYSTEM_FILES <= inventory.keys():
        raise ValueError("Debian package metadata is missing")
    root = folder / "rootfs-metadata"
    for name, content in inventory.items():
        if not allowed_path(name):
            raise ValueError("Unexpected inventory path")
        target = root.joinpath(*PurePosixPath(name).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b64decode(content, validate=True))

    spdx = folder / "image.spdx.json"
    sarif = folder / "image.sarif.json"
    home = folder / "scout-home"
    home.mkdir()
    scanner_env = {**docker.environment, "HOME": str(home), "USERPROFILE": str(home)}
    scanner_env.update({key: os.environ[key] for key in ("ProgramFiles", "ProgramData", "SystemDrive") if key in os.environ})
    scout = [*docker.command, "scout"]
    subprocess.run([*scout, "sbom", "--format", "spdx", "--output", str(spdx), f"fs://{root}"],
                   stdin=subprocess.DEVNULL, timeout=90, check=True, env=scanner_env)
    document = json.loads(spdx.read_bytes())
    python_packages = sum(
        any(ref.get("referenceLocator", "").startswith("pkg:pypi/") for ref in package.get("externalRefs", []))
        for package in document["packages"]
    )
    if python_packages < 71:
        raise ValueError("The final image's installed Python package list is incomplete")
    # Scout's filesystem catalog indexes language metadata. Add Debian binary and
    # source package records directly from the immutable image's dpkg database.
    debian_packages = add_debian_inventory(document, (root / "var/lib/dpkg/status").read_text(encoding="utf-8"),
                                           (root / "etc/os-release").read_text(encoding="utf-8"))
    spdx.write_bytes(json.dumps(document).encode("utf-8"))
    with spdx.open("rb") as source:
        check = subprocess.run([*scout, "cves", "--format", "sarif", "--only-severity", "critical,high",
                                "--exit-code", "--output", str(sarif), "sbom://"],
                               stdin=source, timeout=120, env=scanner_env)
    if check.returncode not in (0, 2) or not sarif.is_file():
        raise RuntimeError("Docker Scout could not scan the installed-package SBOM")
    results = json.loads(sarif.read_bytes())
    findings = sorted({row["ruleId"] for scan in results["runs"] for row in scan.get("results", [])})
    print(json.dumps({"image": image, "sbom": document["spdxVersion"], "packages": len(document["packages"]),
                      "debian_binary_packages": debian_packages, "python_packages": python_packages,
                      "high_or_critical": findings, "coverage": "installed Debian and Python package metadata"}))
    return check.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="immutable local Stage 3C GPU image ID")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="marketpilot-stage3c-inventory-") as scratch:
        folder = Path(scratch)
        config = folder / "docker-config"
        config.mkdir()
        return audit(Docker(config), args.image, folder)


if __name__ == "__main__":
    raise SystemExit(main())
