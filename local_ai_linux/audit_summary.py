"""Summarize audit_layers inventory + Grype directory JSON without executing image binaries."""

from base64 import urlsafe_b64encode
import csv
from collections import Counter
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import re
import sys

if __package__:
    from .audit_layers import PINS, require
else:
    from audit_layers import PINS, require


def summarize(root):
    inventory = root / "layers/inventory.json"
    findings = root / "findings.json"
    data = json.loads(inventory.read_bytes())
    config, count, image = PINS[data["manifest"]]
    require(data["config"] == config and len(data["layers"]) == count)
    results = json.loads(findings.read_bytes())
    entries = data.pop("entries")
    visible = {a["path"]: a for a in entries}
    if any(PurePosixPath(p).name.startswith(".wh.") for p in visible):
        raise ValueError("Requires whiteout resolution")

    def content(a):
        if "renamed" in a:
            path = root / "layers/other" / a["renamed"]
        else:
            path = root / "layers/files" / str(a["layer"]) / a["path"]
        return path.read_text(encoding="utf8")

    def digest(path):
        with path.open("rb") as stream:
            return file_digest(stream, "sha256").hexdigest()

    owners = {}
    packages = {}
    verified = set()
    for path, a in visible.items():
        if re.fullmatch(r"opt/dependencies/[^/]+\.dist-info/METADATA", path):
            meta = content(a)
            name = re.sub(r"[-_.]+", "-", re.search("^Name: (.+)", meta, re.M)[1]).lower()
            packages[name] = re.search("^Version: (.+)", meta, re.M)[1]
        if path.startswith("var/lib/dpkg/info/") and path.endswith(".list"):
            for line in content(a).splitlines():
                name = line.lstrip("/")
                if name.partition("/")[0] in ("bin", "sbin", "lib", "lib64"):
                    name = "usr/" + name
                owners[name] = "dpkg"
        elif path.endswith(".dist-info/RECORD"):
            for row in csv.reader(content(a).splitlines()):
                name = str(PurePosixPath(path).parents[1] / row[0])
                owners[name] = "wheel"
                record = visible.get(name)
                if record and record.get("elf"):
                    encoded = urlsafe_b64encode(bytes.fromhex(record["sha256"])).decode().rstrip("=")
                    if row[1] == "sha256=" + encoded:
                        verified.add(name)
    lock = json.loads(Path(__file__).with_name("linux-amd64-cu126.lock.json").read_bytes())["packages"]
    if packages != {k: v["version"] for k, v in lock.items()}:
        raise ValueError("Installed dependency versions differ from lock")
    binaries = [p for p, a in visible.items() if a.get("elf")]
    matches = results["matches"]
    unique = {}
    for item in matches:
        artifact, vuln = item["artifact"], item["vulnerability"]
        key = (artifact["type"], artifact["name"], artifact["version"], vuln["id"])
        layers = unique.setdefault(key, [vuln["severity"], vuln["fix"]["state"], vuln["fix"]["versions"], set()])[-1]
        for loc in artifact["locations"]:
            _, kind, layer, name = loc["path"].split("/", 3)
            if kind != "files":
                raise ValueError("Check renamed finding manually")
            layers.add(int(layer))
    rows = [[*key, *v[:-1], sorted(v[-1])] for key, v in sorted(unique.items())]
    data.update(
        image=image,
        platform="linux/amd64", scan_scope="Grype directory over separate layer files, not reachability or clearance",
        catalogued_packages=int(re.search(r"gathered packages packages=(\d+)", (root / "scanner.log").read_text())[1]),
        locked_versions_matched=len(packages), wheel_elf_record_hashes_matched=len(verified),
        scanner=results["descriptor"]["version"], database=results["descriptor"]["db"]["status"]["built"],
        hashes={p.name: digest(p) for p in [inventory, findings, root / "scanner.log"]},
        entries=len(entries), regular=sum("sha256" in a for a in entries),
        renamed=sum("renamed" in a for a in entries),
        renamed_elf_or_metadata=sum("renamed" in a and (a.get("elf") or a["path"].endswith(("/METADATA", "/RECORD")))
                                    for a in entries),
        cpan_paths=[a["path"] for a in entries if "cpan/meta/yaml" in (a["path"] + a.get("link", "")).lower()],
        elf_records=sum(bool(a.get("elf")) for a in entries),
        visible_elf=Counter(owners.get(p, "unassigned") for p in binaries),
        unassigned_elf={p: visible[p]["sha256"] for p in binaries if p not in owners},
        dpkg_installed=content(visible["var/lib/dpkg/status"]).count("Status: install ok installed"),
        python_metadata=sum(p.endswith(".dist-info/METADATA") for p in visible),
        raw_matches=len(matches), distinct_ids=len({r[3] for r in rows}),
        severity_per_component=Counter(r[4] for r in rows),
        fields=["type", "package", "version", "id", "severity", "state", "fix_versions", "layers"],
        matches=rows,
    )
    return data


if __name__ == "__main__":
    summary = summarize(Path(sys.argv[1]))
    print("{")
    lines = []
    for key, value in sorted(summary.items()):
        if key in ("matches", "layers"):
            body = "[\n    " + ",\n    ".join(map(json.dumps, value)) + "\n  ]"
        else:
            body = json.dumps(value, sort_keys=True, indent=2).replace("\n", "\n  ")
        lines.append("  " + json.dumps(key) + ": " + body)
    print(",\n".join(lines))
    print("}")
