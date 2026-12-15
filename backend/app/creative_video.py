"""FFmpeg runs only in a pinned, local, resource-limited Docker sandbox."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid4

from app.creative_storage import MAX_BYTES


IMAGE = "docker.io/jrottenberg/ffmpeg@sha256:591aa91d5ca6724a79e2d5d0f99f411b32a5a394afe3ff328ce9785428c1519a"
TIMEOUT = "/usr/bin/timeout"
SIZES = {"1:1": (540, 540), "9:16": (396, 704), "16:9": (704, 396)}
FPS = 15
MEMORY = 192 * 1024 * 1024
SANDBOX_FLAGS = (
    "--pull=never", "--platform=linux/amd64", "--interactive", "--network=none", "--read-only",
    "--user=65532:65532", "--cap-drop=ALL", "--security-opt=no-new-privileges=true", "--security-opt=seccomp=builtin",
    "--memory=192m", "--memory-swap=192m", "--cpus=1", "--pids-limit=32", "--ulimit=cpu=12:12",
    "--ulimit=fsize=10485760:10485760", "--no-healthcheck", "--log-driver=none", f"--entrypoint={TIMEOUT}",
)


class InvalidVideo(ValueError):
    pass


class VideoExecutionUncertain(Exception):
    """The daemon could not prove that a started sandbox and its process tree stopped."""


@dataclass(frozen=True)
class Video:
    data: bytes
    width: int
    height: int
    duration_ms: int
    fps: int
    codec: str


class VideoProvider(Protocol):
    def render(self, frames: tuple[bytes, bytes], ratio: str, seconds: int, job_id: UUID) -> Video: ...


def _validated_configuration(spec):
    host, config = spec["HostConfig"], spec["Config"]
    namespace = spec["NetworkSettings"]["Networks"]
    return (
        host["NetworkMode"] == "none" and not set(namespace) - {"none"}
        and host["ReadonlyRootfs"] and not host["Privileged"] and not spec["Mounts"]
        and not host["Binds"] and not host["Devices"] and not host["DeviceRequests"] and not host["CapAdd"]
        and not host["PortBindings"] and host["IpcMode"] == "private" and not host["PidMode"]
        and host["RestartPolicy"]["Name"] in {"", "no"}
        and config["User"] == "65532:65532" and config["Image"] == IMAGE and not config["Tty"]
        and config["Entrypoint"] == [TIMEOUT]
        and set(host["CapDrop"]) == {"ALL"}
        and set(host["SecurityOpt"]) == {"no-new-privileges=true", "seccomp=builtin"}
        and host["Memory"] == MEMORY and host["MemorySwap"] == MEMORY and host["NanoCpus"] == 10**9
        and host["PidsLimit"] == 32 and host["LogConfig"]["Type"] == "none"
        and {(item["Name"], item["Soft"], item["Hard"]) for item in host["Ulimits"]}
        >= {("cpu", 12, 12), ("fsize", MAX_BYTES, MAX_BYTES)}
    )


class DockerSandbox:
    def __init__(self):
        if os.name == "nt":
            executable = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker/Docker/resources/bin/docker.exe"
            host = "npipe:////./pipe/dockerDesktopLinuxEngine"
        else:
            executable = Path("/usr/bin/docker")
            host = "unix:///var/run/docker.sock"
        self.command = [str(executable), "--host", host]
        self.environment = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "PATH") if name in os.environ}

    def _docker(self, *args):
        # Report only fixed operation names and classifications. CLI output can
        # include host paths and details about other containers.
        operation = "image inspect" if args[:2] == ("image", "inspect") else args[0]
        try:
            return subprocess.run([*self.command, *args], stdin=subprocess.DEVNULL, capture_output=True,
                                  env=self.environment, timeout=4, check=True).stdout
        except subprocess.TimeoutExpired:
            raise InvalidVideo(f"Docker {operation} timed out after 4s") from None
        except FileNotFoundError:
            raise InvalidVideo("Docker CLI missing") from None
        except PermissionError:
            raise InvalidVideo("Docker CLI permission denied") from None
        except subprocess.CalledProcessError as error:
            prefix = (error.stderr or b"")[:2048].lower()
            reason = next((label for marker, label in (
                (b"permission denied", "permission denied"), (b"access is denied", "permission denied"),
                (b"no such image", "pinned image missing"), (b"cannot connect", "daemon unavailable"),
                (b"failed to connect", "daemon unavailable"), (b"connection refused", "daemon unavailable"),
                (b"unknown flag", "unsupported flag"), (b"mount", "mount error"),
            ) if marker in prefix), "CLI failure")
            raise InvalidVideo(f"Docker {operation}: {reason} (exit {error.returncode})") from None

    def verify(self):
        try:
            support = json.loads(self._docker(
                "info", "--format", "{{json .}}",
            ))
            if support["OSType"] != "linux":
                raise InvalidVideo("Docker requires a Linux daemon")
            for key in ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit"):
                if support.get(key) is not True:
                    raise InvalidVideo(f"Docker requires {key}")
            if not any("name=seccomp" in item for item in support["SecurityOptions"]):
                raise InvalidVideo("Docker requires seccomp")
        except InvalidVideo:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise InvalidVideo("Docker daemon metadata unavailable or malformed") from None
        try:
            image = json.loads(self._docker("image", "inspect", IMAGE))[0]
            if (image["Os"], image["Architecture"]) != ("linux", "amd64"):
                raise InvalidVideo("FFmpeg image requires linux/amd64")
            if not any(digest.endswith("@" + IMAGE.split("@")[1]) for digest in image["RepoDigests"] or ()):
                raise InvalidVideo("FFmpeg image digest mismatch")
        except InvalidVideo:
            raise
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise InvalidVideo("FFmpeg image metadata unavailable or malformed") from None

    def run(self, program, arguments, data, *, cap, seconds, job_id):
        # Fixed entry point and streams. The sandbox has no writable mount or daemon socket.
        name = f"marketpilot-video-{uuid4().hex}"
        started = False
        try:
            self._docker("create", *SANDBOX_FLAGS, "--name", name, "--label", f"marketpilot.creative.job={job_id}",
                         IMAGE, "--signal=KILL", str(seconds), program, *arguments)
            spec = json.loads(self._docker("inspect", name))[0]
            if not _validated_configuration(spec):
                raise InvalidVideo("Video container isolation settings mismatch")
            started = True
            return self._exchange(name, data, cap, seconds + 3)
        except InvalidVideo:
            raise
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError, Empty):
            raise InvalidVideo("Video sandbox rejected the operation") from None
        finally:
            try:
                self._docker("rm", "-f", name)
            except (OSError, subprocess.SubprocessError, InvalidVideo):
                if started:
                    raise VideoExecutionUncertain from None

    def _exchange(self, name, data, cap, timeout):
        result = Queue(maxsize=1)
        deadline = monotonic() + timeout
        with subprocess.Popen([*self.command, "start", "--attach", "--interactive", name],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env=self.environment) as process:
            def feed():
                try:
                    with process.stdin:
                        process.stdin.write(data)
                except OSError:
                    pass

            def drain():
                try:
                    with process.stdout:
                        result.put(process.stdout.read(cap + 1))
                except OSError:
                    result.put(b"")

            Thread(target=feed, daemon=True).start()
            Thread(target=drain, daemon=True).start()
            try:
                output = result.get(timeout=timeout)
                if len(output) > cap:
                    raise InvalidVideo("Video sandbox output exceeded its limit")
                status = process.wait(timeout=max(.01, deadline - monotonic()))
                if status == 127:
                    raise InvalidVideo("Video sandbox executable missing (exit 127)")
                if status == 126:
                    raise InvalidVideo("Video sandbox executable inaccessible (exit 126)")
                if status or not output:
                    raise InvalidVideo(f"Video sandbox produced no usable output (exit {status})")
                return output
            finally:
                if process.poll() is None:
                    process.kill()


def _fragment_boxes(data, seconds):
    expected = [b"ftyp", b"moov", *([b"moof", b"mdat"] * seconds), b"mfra"]
    offset = 0
    for box in expected:
        size = int.from_bytes(data[offset:offset+4], "big")
        if size < 8 or data[offset+4:offset+8] != box or offset + size > len(data):
            return False
        offset += size
    return offset == len(data)


def video_metadata(probe, data, ratio, seconds):
    try:
        container = probe["format"]
        [stream] = probe["streams"]
        width, height = SIZES[ratio]
        duration = Decimal(stream["duration"])
        if (set(container["format_name"].split(",")) != {"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}
                or not _fragment_boxes(data, seconds) or probe.get("chapters") or probe.get("programs")
                or stream["codec_type"] != "video" or stream["codec_name"] != "h264" or stream["pix_fmt"] != "yuv420p"
                or (stream["width"], stream["height"]) != (width, height)
                or stream["codec_tag_string"] != "avc1" or stream.get("side_data_list")
                or stream.get("disposition", {}).get("attached_pic")
                or container.get("tags") != {"major_brand": "iso5", "minor_version": "512", "compatible_brands": "iso5iso6mp41"}
                or set(stream.get("tags", {})) - {"language", "handler_name", "vendor_id", "encoder"}
                or any(stream["tags"].get(key) != value for key, value in {
                    "language": "und", "handler_name": "VideoHandler", "encoder": "Lavc libx264",
                }.items())
                or Fraction(stream["avg_frame_rate"]) != FPS or Fraction(stream["r_frame_rate"]) != FPS
                or int(stream["nb_read_packets"]) != seconds * FPS
                or int(stream["nb_read_frames"]) != seconds * FPS
                or duration != seconds):
            raise InvalidVideo
        return Video(data, width, height, int(duration * 1000), FPS, stream["codec_name"])
    except (KeyError, ValueError, TypeError, ZeroDivisionError, InvalidOperation):
        raise InvalidVideo("Unexpected MP4 structure") from None


class TemplateVideoProvider:
    def __init__(self, sandbox: DockerSandbox):
        self.sandbox = sandbox

    def render(self, frames, ratio, seconds, job_id):
        if ratio not in SIZES or type(seconds) is not int or not 6 <= seconds <= 15:
            raise InvalidVideo
        opening, closing = frames
        if not all(frame.startswith(b"\x89PNG\r\n\x1a\n") and len(frame) <= 1024**2 for frame in frames):
            raise InvalidVideo
        width, height = SIZES[ratio]
        self.sandbox.verify()
        data = self.sandbox.run("/usr/local/bin/ffmpeg", (
            "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist", "pipe",
            "-f", "image2pipe", "-c:v", "png", "-framerate", f"2/{seconds}", "-i", "pipe:0",
            "-map", "0:v:0", "-map_metadata", "-1", "-an", "-sn", "-dn",
            "-filter_threads", "1", "-vf", f"scale={width}:{height}:flags=bicubic,setsar=1,fps={FPS}",
            "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "24", "-g", str(FPS),
            "-pix_fmt", "yuv420p", "-fflags", "+bitexact", "-flags:v", "+bitexact",
            "-t", str(seconds), "-fs", str(MAX_BYTES), "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
            "-f", "mp4", "pipe:1",
        ), opening + closing + closing, cap=MAX_BYTES, seconds=14, job_id=job_id)
        report = self.sandbox.run("/usr/local/bin/ffprobe", (
            "-v", "error", "-protocol_whitelist", "pipe", "-threads", "1", "-f", "mov", "-count_packets", "-count_frames",
            "-show_streams", "-show_format", "-show_chapters", "-show_programs", "-of", "json", "pipe:0",
        ), data, cap=32768, seconds=6, job_id=job_id)
        try:
            probe = json.loads(report)
        except (ValueError, UnicodeError):
            raise InvalidVideo from None
        return video_metadata(probe, data, ratio, seconds)
