from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

from app.creative_video import DockerSandbox, InvalidVideo, TemplateVideoProvider, video_metadata
from app.main import app


def test_video_openapi_advertises_protected_private_media_and_duration():
    schema = app.openapi()
    create = schema["components"]["schemas"]["ImageJobCreate"]
    assert "duration_seconds" not in create["required"]
    assert create["properties"]["duration_seconds"]["anyOf"][0] == {"type": "integer", "maximum": 15, "minimum": 6}
    route = schema["paths"]["/api/v1/businesses/{business_id}/creative-assets/{asset_id}/media"]
    assert set(route["get"]["responses"]["206"]["content"]) == {"video/mp4"}
    assert "416" in route["get"]["responses"] and "head" in route


def _sample_probe():
    return {
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2",
                   "tags": {"major_brand": "iso5", "minor_version": "512", "compatible_brands": "iso5iso6mp41"}},
        "streams": [{"codec_type": "video", "codec_name": "h264", "codec_tag_string": "avc1", "pix_fmt": "yuv420p",
                     "width": 396, "height": 704, "duration": "6.000000", "r_frame_rate": "15/1", "avg_frame_rate": "15/1",
                     "nb_read_packets": "90", "nb_read_frames": "90",
                     "tags": {"language": "und", "handler_name": "VideoHandler", "encoder": "Lavc libx264"}}],
    }


@pytest.mark.parametrize("defect", ["audio", "chapter", "metadata", "variable_fps", "truncated", "oversize", "frame_count"])
def test_probe_rejects_unexpected_mp4_structure(defect):
    boxes = [b"ftyp", b"moov", *([b"moof", b"mdat"] * 6), b"mfra"]
    movie = b"".join(b"\0\0\0\x08" + box for box in boxes)
    probe = _sample_probe()
    assert video_metadata(deepcopy(probe), movie, "9:16", 6).fps == 15
    if defect == "audio":
        probe["streams"].append({"codec_type": "audio"})
    elif defect == "chapter":
        probe["chapters"] = [{"start": 0}]
    elif defect == "metadata":
        probe["format"]["tags"]["title"] = "private synthetic metadata"
    elif defect == "variable_fps":
        probe["streams"][0]["avg_frame_rate"] = "30/1"
    elif defect == "truncated":
        movie = movie[:-1]
    elif defect == "oversize":
        probe["streams"][0]["width"] = 10000
    else:
        probe["streams"][0]["nb_read_frames"] = "89"
    with pytest.raises(InvalidVideo):
        video_metadata(probe, movie, "9:16", 6)


@pytest.mark.parametrize(("detail", "reason"), [
    (b"permission denied", "permission denied"),
    (b"failed to connect to the docker API", "daemon unavailable"),
    (b"x" * 2048 + b"permission denied", "CLI failure"),
])
def test_preflight_cli_failure_is_redacted(monkeypatch, detail, reason):
    def deny(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "docker", stderr=detail + b": private diagnostic")

    monkeypatch.setattr(subprocess, "run", deny)
    with pytest.raises(InvalidVideo) as failure:
        DockerSandbox().verify()
    assert str(failure.value) == f"Docker info: {reason} (exit 1)"


@pytest.mark.parametrize(("override", "reason"), [
    ({"MemoryLimit": False}, "Docker requires MemoryLimit"),
    ({"SwapLimit": False}, "Docker requires SwapLimit"),
    ({"CpuCfsQuota": False}, "Docker requires CpuCfsQuota"),
    ({"PidsLimit": False}, "Docker requires PidsLimit"),
    ({"SecurityOptions": []}, "Docker requires seccomp"),
    ({}, "FFmpeg image digest mismatch"),
])
def test_preflight_rejects_unsafe_daemon_or_image(monkeypatch, override, reason):
    sandbox = DockerSandbox()
    info = {"OSType": "linux", "MemoryLimit": True, "SwapLimit": True, "CpuCfsQuota": True,
            "PidsLimit": True, "SecurityOptions": ["name=seccomp,profile=builtin"]}
    info.update(override)
    image = {"Os": "linux", "Architecture": "amd64", "RepoDigests": ["unexpected"]}
    replies = iter([json.dumps(info), json.dumps([image])])
    monkeypatch.setattr(sandbox, "_docker", lambda *args: next(replies))
    with pytest.raises(InvalidVideo) as failure:
        sandbox.verify()
    assert str(failure.value) == reason


@pytest.mark.skipif(os.environ.get("MARKETPILOT_TEST_VIDEO") != "1", reason="requires the preloaded sandbox")
@pytest.mark.parametrize("tool", ["ffmpeg", "ffprobe"])
def test_pinned_video_tools(tool):
    sandbox = DockerSandbox()
    sandbox.verify()
    output = sandbox.run(f"/usr/local/bin/{tool}", ("-version",), b"", cap=16384, seconds=3, job_id=uuid4())
    if output.split()[:3] != [tool.encode("ascii"), b"version", b"8.1.3"]:
        pytest.fail(f"Pinned {tool} version mismatch")


@pytest.mark.skipif(os.environ.get("MARKETPILOT_TEST_VIDEO") != "1", reason="requires the preloaded sandbox")
@pytest.mark.parametrize(("ratio", "seconds"), [("9:16", 6), ("1:1", 10), ("16:9", 15)])
def test_pinned_synthetic_video_is_reproducible(ratio, seconds):
    fixture = Path(__file__).resolve().parents[1] / "app" / "creative_fixtures" / "demo.png"
    frame = fixture.read_bytes()
    renderer = TemplateVideoProvider(DockerSandbox())
    first = renderer.render((frame, frame), ratio, seconds, uuid4())
    assert (first.codec, first.duration_ms, first.fps) == ("h264", seconds * 1000, 15)
    assert first == renderer.render((frame, frame), ratio, seconds, uuid4())


@pytest.mark.skipif(os.environ.get("MARKETPILOT_TEST_VIDEO") != "1", reason="requires the preloaded sandbox")
def test_effective_sandbox_and_wall_limit():
    sandbox = DockerSandbox()
    sandbox.verify()
    # These fixed diagnostics exercise the same container as the real encode/probe.
    status = sandbox.run("/usr/bin/cat", ("/proc/self/status",), b"", cap=16384, seconds=3, job_id=uuid4())
    assert b"Uid:\t65532" in status and b"NoNewPrivs:\t1" in status and b"Seccomp:\t2" in status
    assert b"CapEff:\t0000000000000000" in status
    with pytest.raises(InvalidVideo):
        sandbox.run("/usr/bin/sleep", ("8",), b"", cap=16, seconds=1, job_id=uuid4())
