from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, Timer
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from audit_inventory import add_debian_inventory, allowed_path
from bundle import CUDA, HERE, verify_model, verify_wheels
from protocol import Failure, HEADER, MAX_SEED, METRICS, Op, ProtocolError, RGB_BYTES, Request, receive, send, visual_prompt
from runtime import FAKE_MODES, CheckerGate, Rejected as FrameRejected, checked_pixels, fake_generate, serve
from stage_review_model import LEGACY_CACHE_NAME, ModelUnavailable, UntrustedModel, _cache_file, _snapshot
from supervisor import Client, Docker, Rejected, RuntimeCanceled, SandboxError, UncertainStop, benchmark, gpu_hold, open_runtime


NONCE = bytes(range(16))
IMAGE = os.environ.get("MARKETPILOT_LINUX_FAKE_IMAGE")
GPU_IMAGE = os.environ.get("MARKETPILOT_LINUX_GPU_IMAGE")
PROOF_IMAGE = os.environ.get("MARKETPILOT_LINUX_GPU_PROOF_IMAGE")
GPU_MODEL = os.environ.get("MARKETPILOT_LINUX_GPU_MODEL")
GPU_APPROVAL = os.environ.get("MARKETPILOT_LINUX_GPU_APPROVAL")


def _capture_prefix(stream, prefix):
    while chunk := stream.read(4096):
        prefix.extend(chunk[:max(0, 2049 - len(prefix))])


class FakeTestDocker(Docker):
    def _run(self, *arguments):
        if arguments[0] != "create" or arguments[-1] not in FAKE_MODES:
            return super()._run(*arguments)

        # The first create can wake Docker Desktop from Resource Saver even
        # after info and image inspect succeed. Give only fake tests that time.
        timeout = 20 if os.name == "nt" else 8
        stdout, stderr = bytearray(), bytearray()
        timed_out = False
        try:
            with subprocess.Popen([*self.command, *arguments], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=self.environment) as process:
                readers = [Thread(target=_capture_prefix, args=(stream, prefix), daemon=True)
                           for stream, prefix in ((process.stdout, stdout), (process.stderr, stderr))]
                for reader in readers:
                    reader.start()
                try:
                    exit_code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    process.kill()
                    exit_code = process.wait(timeout=5)
                for reader in readers:
                    reader.join(timeout=1)
                if any(reader.is_alive() for reader in readers):
                    raise SandboxError("Docker fake create output did not close")
        except (OSError, subprocess.TimeoutExpired):
            raise SandboxError("Docker fake create could not start or confirm CLI exit") from None

        if timed_out or exit_code != 0 or len(stdout) > 2048:
            diagnostic = stderr[:2048].lower()
            reason = next((label for marker, label in (
                (b"context deadline exceeded", "daemon deadline"),
                (b"cannot connect to the docker daemon", "daemon unavailable"),
                (b"the system cannot find the file specified", "daemon endpoint or resource missing"),
                (b"no such image", "image missing"),
                (b"already in use", "resource conflict"),
                (b"no space left on device", "disk full"),
                (b"permission denied", "permission denied"),
            ) if marker in diagnostic), "redacted" if diagnostic else "empty")
            status = f"timed out after {timeout}s, CLI exit {exit_code}" if timed_out else f"exit {exit_code}"
            raise SandboxError(f"Docker fake create failed ({status}, stdout={len(stdout)} captured bytes, "
                               f"stderr={len(stderr)} captured bytes, diagnostic={reason})")
        return bytes(stdout)


class ContractTests(unittest.TestCase):
    def test_fake_create_allows_windows_wake_time_without_replaying(self):
        cli = object.__new__(FakeTestDocker)
        cli.command, cli.environment = ["synthetic-docker"], {}
        budget = 20 if os.name == "nt" else 8
        process = SimpleNamespace(stdout=BytesIO(), stderr=BytesIO(), kill=Mock(),
                                  wait=Mock(side_effect=[subprocess.TimeoutExpired("synthetic-docker", budget), 1]))
        with patch("supervisor.subprocess.Popen") as launch:
            launch.return_value.__enter__.return_value = process
            with self.assertRaisesRegex(SandboxError, f"timed out after {budget}s, CLI exit 1"):
                cli._run("create", "fake")
        launch.assert_called_once()
        process.kill.assert_called_once_with()
        self.assertEqual([call.kwargs["timeout"] for call in process.wait.call_args_list], [budget, 5])

    def test_fake_create_failure_caps_and_redacts_diagnostics(self):
        cli = object.__new__(FakeTestDocker)
        cli.command = [sys.executable, "-I", "-B", "-c", (
            "import sys; sys.stdout.write('private-stdout' * 1000); "
            "sys.stderr.write('Cannot connect to the Docker daemon: private-stderr' * 1000); sys.exit(7)"
        )]
        cli.environment = {name: value for name, value in os.environ.items() if name.upper() == "SYSTEMROOT"}
        with self.assertRaisesRegex(SandboxError, r"exit 7, stdout=2049 captured bytes, stderr=2049 captured bytes, "
                                    r"diagnostic=daemon unavailable") as failure:
            cli._run("create", "fake")
        self.assertNotIn("private-", str(failure.exception))

    def test_model_staging_distinguishes_missing_snapshot_from_invalid_artifact(self):
        manifest = {"repository": "official/model", "revision": "pinned"}
        with TemporaryDirectory() as directory:
            hub = Path(directory).resolve()
            with self.assertRaises(ModelUnavailable):
                _snapshot(hub, manifest)
            snapshot = hub / LEGACY_CACHE_NAME / "snapshots" / "pinned"
            snapshot.mkdir(parents=True)
            found, blobs = _snapshot(hub, manifest)
            self.assertEqual(found, snapshot)
            expected = sha256(b"reviewed").hexdigest()
            with self.assertRaisesRegex(UntrustedModel, "Artifact missing"):
                _cache_file(found, blobs, "weights", expected)
            (snapshot / "weights").write_bytes(b"changed")
            with self.assertRaisesRegex(UntrustedModel, "SHA-256 differs"):
                _cache_file(found, blobs, "weights", expected)

    def test_model_staging_accepts_shared_blob_and_rejects_cache_escape(self):
        with TemporaryDirectory() as directory:
            hub = Path(directory).resolve()
            snapshot = hub / "snapshot"
            blobs = hub / "blobs"
            snapshot.mkdir()
            blobs.mkdir()
            expected = sha256(b"reviewed").hexdigest()
            shared = blobs / "reviewed"
            shared.write_bytes(b"reviewed")
            escape = hub / "outside"
            escape.write_bytes(b"reviewed")
            try:
                (snapshot / "allowed").symlink_to(shared)
                (snapshot / "escape").symlink_to(escape)
            except OSError as error:
                self.skipTest(f"Creating symlinks is unavailable: {error.winerror if os.name == 'nt' else error.errno}")
            self.assertEqual(_cache_file(snapshot, (blobs,), "allowed", expected), shared)
            with self.assertRaisesRegex(UntrustedModel, "leaves the allowed blob directories"):
                _cache_file(snapshot, (blobs,), "escape", expected)

    def test_wrong_nonce_oversized_and_duplicate_frames_are_rejected(self):
        for data in (HEADER.pack(b"MPIB", 1, Op.IMAGE, b"x" * 16, METRICS.size + RGB_BYTES),
                     HEADER.pack(b"MPIB", 1, Op.IMAGE, NONCE, METRICS.size + RGB_BYTES + 1),
                     b"truncated"):
            with self.subTest(data=data), patch("supervisor.secrets.token_bytes", return_value=NONCE):
                process = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(data))
                with self.assertRaises(SandboxError):
                    Client(process).exchange(Op.INFER, Op.IMAGE, Request(0, 0, 1).pack())

        stdout = BytesIO()
        send(stdout, Op.IMAGE, NONCE, bytes(METRICS.size + RGB_BYTES))
        send(stdout, Op.IMAGE, NONCE, bytes(METRICS.size + RGB_BYTES))
        stdout.seek(0)
        client = Client(SimpleNamespace(stdin=BytesIO(), stdout=stdout))
        with patch("supervisor.secrets.token_bytes", return_value=NONCE):
            client.exchange(Op.INFER, Op.IMAGE, Request(0, 0, 1).pack())
            with self.assertRaises(SandboxError):
                client.finish()

    def test_audit_materializes_only_expected_package_metadata(self):
        self.assertTrue(allowed_path("var/lib/dpkg/status"))
        self.assertTrue(allowed_path("opt/dependencies/torch-2.14.1+cu126.dist-info/METADATA"))
        for path in ("../.env", "/etc/os-release", "opt/dependencies/../torch-2.14.1.dist-info/RECORD",
                     "opt/dependencies/CON.dist-info/RECORD", "opt/dependencies/torch-2.14.1.dist-info/other"):
            self.assertFalse(allowed_path(path), path)

    def test_audit_includes_installed_debian_binary_and_source_packages(self):
        records = []
        for name, source, state in (("libc6", "glibc", "install ok installed"),
                                    ("libssl3t64", "openssl", "install ok installed"),
                                    ("perl-base", "perl", "install ok installed"),
                                    ("removed", "removed", "deinstall ok config-files")):
            records.append(f"Package: {name}\nSource: {source}\nStatus: {state}\nArchitecture: amd64\nVersion: 1.0")
        document = {"packages": []}
        count = add_debian_inventory(document, "\n\n".join(records), 'ID=debian\nVERSION_ID="13"\nVERSION_CODENAME=trixie\n')
        self.assertEqual(count, 3)
        self.assertEqual({package["name"] for package in document["packages"]},
                         {"libc6", "glibc", "libssl3t64", "openssl", "perl-base", "perl"})
        self.assertTrue(all(item["relationshipType"] == "GENERATED_FROM" for item in document["relationships"]))

    def test_visual_request_has_exact_stage_3_framing(self):
        data = BytesIO()
        send(data, Op.INFER, NONCE, Request(1, 0, 42).pack())
        self.assertEqual(data.getvalue(), bytes.fromhex("4d5049420105000102030405060708090a0b0c0d0e0f0000000a0100000000000000002a"))
        self.assertEqual(receive(BytesIO(data.getvalue()), Op.INFER, nonce=NONCE)[2], Request(1, 0, 42).pack())

    def test_stage2_visual_semantics_match_the_wire_protocol(self):
        with patch.object(sys, "path", [str(HERE.parent / "backend"), *sys.path]):
            from app.creative_background import BackgroundFrame, BackgroundRequest, VisualPalette, VisualSubject, build_visual_prompt

        for subject, subject_code in ((VisualSubject.ABSTRACT, 0), (VisualSubject.COFFEE, 1)):
            for palette, palette_code in ((VisualPalette.BLUE, 0), (VisualPalette.AMBER, 1)):
                for seed in (0, MAX_SEED):
                    backend = build_visual_prompt(BackgroundRequest(subject, palette, seed))
                    request = Request(subject_code, palette_code, seed)
                    self.assertEqual(visual_prompt(request), (backend.positive, backend.negative))
                    self.assertEqual(len(BackgroundFrame(fake_generate(request, "fake")[0]).pixels), RGB_BYTES)

    def test_terminal_rejection_with_trailing_bytes_is_a_protocol_failure(self):
        response = BytesIO()
        send(response, Op.ERROR, NONCE, bytes([Failure.REJECTED]))
        response.write(b"unapproved trailing frame")
        response.seek(0)
        process = SimpleNamespace(stdin=BytesIO(), stdout=response, wait=lambda timeout: 1)
        with patch("supervisor.secrets.token_bytes", return_value=NONCE):
            with self.assertRaisesRegex(SandboxError, "final frame"):
                Client(process).exchange(Op.INFER, Op.IMAGE, Request(0, 0, 42).pack())

    def test_cancellation_during_final_read_never_releases_a_frame(self):
        cancel = Event()

        class CancelOnFrame(BytesIO):
            def read(self, count=-1):
                data = super().read(count)
                if count == METRICS.size + RGB_BYTES:
                    cancel.set()
                return data

        stdout = CancelOnFrame()
        send(stdout, Op.IMAGE, NONCE, bytes(METRICS.size + RGB_BYTES))
        stdout.seek(0)
        client = Client(SimpleNamespace(stdin=BytesIO(), stdout=stdout))
        with patch("supervisor.secrets.token_bytes", return_value=NONCE), self.assertRaises(RuntimeCanceled):
            client.exchange(Op.INFER, Op.IMAGE, Request(0, 0, 42).pack(), cancel=cancel)
        self.assertFalse(client.available)

    def test_checker_gate_requires_a_real_successful_call_for_each_frame(self):
        class Checker:
            result = [False]

            def forward(self):
                return None, self.result

        checker = Checker()
        pipeline = SimpleNamespace(safety_checker=checker, feature_extractor=object())
        gate = CheckerGate(pipeline, Checker, MemoryError)
        pixels = bytes(RGB_BYTES)
        image = SimpleNamespace(mode="RGB", size=(512, 512), tobytes=lambda: pixels)
        frame = SimpleNamespace(nsfw_content_detected=[False], images=[image])
        for decision, reason in (([True], Failure.REJECTED), (None, Failure.CHECKER)):
            checker.result = decision
            gate.begin()
            with self.assertRaises(FrameRejected) as blocked:
                checker.forward()
            self.assertEqual(blocked.exception.reason, reason)
            with self.assertRaises(FrameRejected):
                gate.pixels(frame)
            checker.result = [False]
            with self.assertRaises(FrameRejected):
                checker.forward()  # A caught rejection cannot be replaced by a second decision.
            with self.assertRaises(FrameRejected):
                gate.pixels(frame)
        checker.result = [False]
        gate.begin()
        checker.forward()
        self.assertEqual(gate.pixels(frame), pixels)
        with self.assertRaises(FrameRejected):
            checker.forward()
        with self.assertRaises(FrameRejected):
            gate.pixels(frame)
        gate.begin()
        with self.assertRaises(FrameRejected):
            gate.pixels(frame)
        pipeline.safety_checker = None
        with self.assertRaises(FrameRejected):
            gate.begin()
        with self.assertRaises(FrameRejected):
            CheckerGate(pipeline, Checker, MemoryError)

    def test_invalid_headers_and_inputs_never_allocate_unbounded_reads(self):
        for op, nonce, size in ((Op.IMAGE, NONCE, 2**32 - 1), (Op.IMAGE, bytes(16), RGB_BYTES + METRICS.size),
                                (Op.READY, NONCE, METRICS.size), (Op.IMAGE, NONCE, RGB_BYTES + METRICS.size)):
            with self.subTest(op=op, size=size), self.assertRaises(ProtocolError):
                receive(BytesIO(HEADER.pack(b"MPIB", 1, op, nonce, size)), Op.IMAGE, nonce=NONCE)
        for invalid in (Request(2, 0, 42), Request(0, False, 42), Request(0, 0, -1), Request(0, 0, MAX_SEED + 1)):
            with self.assertRaises(ProtocolError):
                invalid.pack()

    def test_wrong_response_nonce_is_rejected(self):
        data = BytesIO()
        send(data, Op.BOOTED, b"x" * 16)
        data.seek(0)
        with self.assertRaises(ProtocolError):
            receive(data, Op.BOOTED, nonce=NONCE)

    def test_fake_rgb_is_deterministic_and_checker_denials_have_no_frame(self):
        request = Request(1, 1, 42)
        first = fake_generate(request, "fake")
        self.assertEqual(first, fake_generate(request, "fake"))
        self.assertEqual(len(first[0]), RGB_BYTES)
        frame = SimpleNamespace(mode="RGB", size=(512, 512), tobytes=lambda: first[0])
        self.assertEqual(checked_pixels(SimpleNamespace(nsfw_content_detected=[False], images=[frame])), first[0])
        for flags, failure in ((None, Failure.CHECKER), ([0], Failure.CHECKER), ([True], Failure.REJECTED)):
            with self.assertRaises(FrameRejected) as rejected:
                checked_pixels(SimpleNamespace(nsfw_content_detected=flags, images=[frame]))
            self.assertEqual(rejected.exception.reason, failure)

    def test_failed_boundary_never_loads_a_model(self):
        request, reply = BytesIO(), BytesIO()
        for op in (Op.HELLO, Op.PROBE, Op.LOAD):
            send(request, op, NONCE)
        request.seek(0)
        with (patch("runtime.prove_boundary", side_effect=PermissionError), patch("runtime.Diffusion") as model):
            self.assertEqual(serve(request, reply, "gpu"), 1)
        model.assert_not_called()
        reply.seek(0)
        self.assertEqual(receive(reply, Op.BOOTED, nonce=NONCE)[2], b"")
        self.assertEqual(receive(reply, Op.ERROR, nonce=NONCE)[2], bytes([Failure.PROBE]))
        self.assertEqual(reply.read(), b"")

    def test_model_verification_refuses_unknown_file_or_missing_checker_index(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with self.assertRaises(ValueError):
                verify_model(root)
            (root / "unapproved.pkl").write_bytes(b"fixture")
            with self.assertRaises(ValueError):
                verify_model(root)

    def test_wheel_lock_rejects_tampering_unverified_sources_and_weak_versions(self):
        versions = {**CUDA, "accelerate": "1.16.0", "diffusers": "0.43.0", "filelock": "4.3.0",
                    "huggingface-hub": "2.6.0", "pillow": "13.0.0", "safetensors": "0.8.0",
                    "setuptools": "84.1.0", "transformers": "5.27.0"}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            lock = {"schema": 1, "target": "linux-amd64-cp312-cu126", "packages": {}}
            for package, version in versions.items():
                filename = f"{package.replace('-', '_')}-{version}-cp312-cp312-manylinux_2_28_x86_64.whl"
                content = f"synthetic fixture for {package}".encode()
                (root / filename).write_bytes(content)
                location = "https://download.pytorch.org/whl/cu126/" if package in CUDA else "https://files.pythonhosted.org/"
                lock["packages"][package] = {"version": version, "wheel": filename, "sha256": sha256(content).hexdigest(),
                                             "source": "pytorch-cu126" if package in CUDA else "pypi", "url": location + filename}

            def write(candidate):
                data = json.dumps(candidate).encode()
                (root / "linux-amd64-cu126.lock.json").write_bytes(data)
                return sha256(data).hexdigest()

            digest = write(lock)
            self.assertEqual(len(verify_wheels(root, digest).splitlines()), len(versions))
            with self.assertRaises(ValueError):
                verify_wheels(root, "0" * 64)
            invalid = deepcopy(lock)
            invalid["packages"]["torch"]["source"] = "pypi"
            with self.assertRaises(ValueError):
                verify_wheels(root, write(invalid))
            invalid = deepcopy(lock)
            wheel = invalid["packages"]["filelock"]["wheel"].replace("4.3.0", "4.2.4")
            (root / wheel).write_bytes(b"older fixture")
            invalid["packages"]["filelock"].update(version="4.2.4", wheel=wheel, url="https://files.pythonhosted.org/" + wheel)
            with self.assertRaisesRegex(ValueError, "audited floor"):
                verify_wheels(root, write(invalid))
            (root / wheel).unlink()
            (root / lock["packages"]["torch"]["wheel"]).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "digest verification"):
                verify_wheels(root, write(lock))

    def test_confirmed_stop_releases_hold_and_uncertain_stop_keeps_exclusion(self):
        with TemporaryDirectory() as folder, patch("supervisor.Path.home", return_value=Path(folder).resolve()):
            marker = Path(folder) / ".marketpilot-stage3b" / "gpu.hold"
            with gpu_hold("fixture", "engine", "container", [True]):
                self.assertTrue(marker.exists())
                with self.assertRaises(FileExistsError), gpu_hold("second", "engine", "container", [True]):
                    self.fail("a second run must not acquire the hold")
            self.assertFalse(marker.exists())
            with self.assertRaises(UncertainStop), gpu_hold("unknown", "engine", "container", [False]):
                raise UncertainStop("simulated daemon disconnect")
            self.assertEqual(json.loads(marker.read_text())["nonce"], "unknown")


@unittest.skipUnless(IMAGE, "requires an explicitly built, immutable fake image ID")
class DockerRuntimeTests(unittest.TestCase):
    def setUp(self):
        config = self.enterContext(TemporaryDirectory(prefix="marketpilot-stage3b-test-docker-"))
        self.docker = FakeTestDocker(config)
        self.created = []
        create = self.docker.create

        def record(*arguments):
            container = create(*arguments)
            self.created.append(container)
            return container

        self.enterContext(patch.object(self.docker, "create", side_effect=record))
        self.addCleanup(self.assert_containers_gone)

    def assert_containers_gone(self):
        for container in self.created:
            self.assertFalse(self.docker._run("container", "ls", "--all", "--filter", f"id={container}", "--quiet").strip())

    def test_20_frames_and_repeat_digest_after_verified_isolation(self):
        first = benchmark(self.docker, IMAGE, "fake")
        second = benchmark(self.docker, IMAGE, "fake")
        self.assertEqual(first["frames"], 20)
        self.assertEqual(first["output_digest"], second["output_digest"])
        self.assertGreaterEqual(first["seccomp_filters"], 2)
        self.assertGreaterEqual(first["landlock_abi"], 3)
        self.assertEqual(first["apparmor_enforced"], self.docker.apparmor)

    def test_unexpected_mount_is_refused_before_start_and_removed(self):
        inspect = self.docker.inspect

        def change_spec(container):
            spec = inspect(container)
            if spec["State"]["Status"] == "created":
                spec["Mounts"].append({"Destination": "/unapproved"})
            return spec

        with patch.object(self.docker, "inspect", side_effect=change_spec), patch.object(self.docker, "attach") as attach:
            states = []
            with self.assertRaisesRegex(SandboxError, "required isolation"), open_runtime(self.docker, IMAGE, "fake", stopped=states):
                self.fail("invalid container spec started")
            self.assertEqual(states, [(0, False)])
        attach.assert_not_called()

    def test_timeout_and_cancellation_confirm_container_removed(self):
        request = Request(0, 0, 42).pack()
        for cancellation in (False, True):
            with self.subTest(cancellation=cancellation):
                stopped = []
                cancel = Event()
                timer = Timer(0.2, cancel.set)
                try:
                    error = RuntimeCanceled if cancellation else TimeoutError
                    with self.assertRaises(error), open_runtime(self.docker, IMAGE, "fake-stall", stopped=stopped) as session:
                        if cancellation:
                            timer.start()
                        session[0].exchange(Op.INFER, Op.IMAGE, request, cancel=cancel, seconds=2 if cancellation else 0.2)
                finally:
                    timer.cancel()
                self.assertEqual(stopped, [(137, False)])

    def test_child_crash_and_cgroup_oom_return_no_pixels(self):
        for mode, expected in (("fake-crash", (22, False)), ("fake-cgroup-oom", (137, True))):
            with self.subTest(mode=mode):
                stopped = []
                with self.assertRaises(SandboxError), open_runtime(self.docker, IMAGE, mode, stopped=stopped) as session:
                    session[0].exchange(Op.INFER, Op.IMAGE, Request(0, 0, 42).pack())
                self.assertEqual(stopped, [expected])

    def test_fake_checker_failure_rejection_and_oom_return_no_frame(self):
        for mode, failure in (("fake-checker", Failure.CHECKER), ("fake-reject", Failure.REJECTED), ("fake-oom", Failure.OOM)):
            with self.subTest(mode=mode):
                stopped = []
                with self.assertRaises(Rejected) as rejected, open_runtime(self.docker, IMAGE, mode, stopped=stopped) as session:
                    session[0].exchange(Op.INFER, Op.IMAGE, Request(0, 0, 42).pack())
                self.assertEqual(rejected.exception.reason, failure)
                self.assertEqual(stopped, [(1, False)])

    @unittest.skipUnless(os.environ.get("MARKETPILOT_LINUX_TEST_DEVICE") == "1", "requires an explicit GPU device check")
    def test_gpu_device_probes_exclude_each_other_across_docker_clients(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            first_home, second_home = base / "first", base / "second"
            first_home.mkdir()
            second_home.mkdir()
            config = self.enterContext(TemporaryDirectory(prefix="marketpilot-stage3b-test-docker-"))
            other = Docker(config)
            self.assertEqual(other.daemon_id, self.docker.daemon_id)
            stopped = []
            with (patch("supervisor.Path.home", return_value=first_home),
                  open_runtime(self.docker, IMAGE, "device-probe", stopped=stopped) as (_, evidence, _, _)):
                self.assertGreaterEqual(evidence[0], 2)
                with (patch("supervisor.Path.home", return_value=second_home), self.assertRaises(UncertainStop),
                      open_runtime(other, IMAGE, "device-probe")):
                    self.fail("a second device probe bypassed the daemon's exclusive name")
                self.assertTrue((second_home / ".marketpilot-stage3b" / "gpu.hold").is_file())
            self.assertEqual(stopped, [(0, False)])
            self.assertFalse((first_home / ".marketpilot-stage3b" / "gpu.hold").exists())

    @unittest.skipUnless(os.environ.get("MARKETPILOT_LINUX_TEST_DEVICE") == "1", "requires an explicit GPU device check")
    def test_failed_reap_keeps_hold_until_independent_reconciliation(self):
        with TemporaryDirectory() as folder, patch("supervisor.Path.home", return_value=Path(folder).resolve()):
            marker = Path(folder) / ".marketpilot-stage3b" / "gpu.hold"
            try:
                with patch.object(self.docker, "reap", side_effect=UncertainStop("synthetic daemon disconnect")):
                    with self.assertRaises(UncertainStop), open_runtime(self.docker, IMAGE, "device-probe"):
                        pass
                self.assertTrue(marker.is_file())
                with self.assertRaises(FileExistsError), open_runtime(self.docker, IMAGE, "device-probe"):
                    self.fail("unconfirmed stop released GPU capacity")
            finally:
                if marker.is_file() and self.created:
                    identity = json.loads(marker.read_text())["nonce"]
                    spec = self.docker.inspect(self.created[-1])
                    self.assertEqual(spec["State"]["Pid"], 0)
                    self.assertEqual(self.docker.reap(self.created[-1], identity), (0, False))
                    marker.unlink()


@unittest.skipUnless(GPU_IMAGE and GPU_MODEL and GPU_APPROVAL, "requires the reviewed GPU image, model copy and lock approval")
class RealGpuRuntimeTests(unittest.TestCase):
    def test_cancel_live_inference_and_recover_in_a_new_container(self):
        self.assertEqual(sha256((HERE / "linux-amd64-cu126.lock.json").read_bytes()).hexdigest(), GPU_APPROVAL)
        model = Path(GPU_MODEL).absolute()
        verify_model(model)
        config = self.enterContext(TemporaryDirectory(prefix="marketpilot-stage3b-test-docker-"))
        docker = Docker(config)
        request = Request(0, 0, 42).pack()
        stopped = []
        cancel = Event()
        timer = Timer(0.5, cancel.set)
        with open_runtime(docker, GPU_IMAGE, "gpu-probe", lock=GPU_APPROVAL):
            pass
        try:
            with (self.assertRaises(RuntimeCanceled),
                  open_runtime(docker, GPU_IMAGE, "gpu", model=model, lock=GPU_APPROVAL, stopped=stopped) as session):
                # Separate client and hold directory, with the first live model holding the only daemon slot.
                with TemporaryDirectory(prefix="marketpilot-stage3c-contender-") as contender:
                    contender_home = Path(contender).resolve()
                    other = Docker(contender_home)
                    self.assertEqual(other.daemon_id, docker.daemon_id)
                    with (patch("supervisor.Path.home", return_value=contender_home), self.assertRaises(UncertainStop),
                          open_runtime(other, GPU_IMAGE, "gpu-probe", lock=GPU_APPROVAL)):
                        self.fail("a second client entered the active GPU model's reservation")
                timer.start()
                session[0].exchange(Op.INFER, Op.IMAGE, request, cancel=cancel)
        finally:
            timer.cancel()
        self.assertEqual(stopped, [(137, False)])
        with open_runtime(docker, GPU_IMAGE, "gpu", model=model, lock=GPU_APPROVAL, stopped=stopped) as session:
            response = session[0].exchange(Op.INFER, Op.IMAGE, request)
            self.assertEqual(len(response[METRICS.size:]), RGB_BYTES)
            self.assertGreater(METRICS.unpack_from(response)[1], 0)
        self.assertEqual(stopped, [(137, False), (0, False)])

    @unittest.skipUnless(PROOF_IMAGE, "requires the separately built GPU proof image")
    def test_checker_positive_missing_and_exception_return_only_terminal_error(self):
        model, docker = self.proof_inputs()
        request = Request(0, 0, 42).pack()
        for mode, reason in (("gpu-checker-positive", Failure.REJECTED), ("gpu-checker-missing", Failure.CHECKER),
                             ("gpu-checker-error", Failure.CHECKER)):
            with self.subTest(mode=mode):
                stopped = []
                with (self.assertRaises(Rejected) as rejected,
                      open_runtime(docker, PROOF_IMAGE, mode, model=model, lock=GPU_APPROVAL, stopped=stopped) as session):
                    session[0].exchange(Op.INFER, Op.IMAGE, request)
                self.assertEqual(rejected.exception.reason, reason)
                self.assertEqual(stopped, [(1, False)])
        with self.assertRaisesRegex(SandboxError, "reviewed runtime profile"):
            with open_runtime(docker, PROOF_IMAGE, "gpu", model=model, lock=GPU_APPROVAL):
                self.fail("proof image admitted to the regular GPU role")
        with self.assertRaisesRegex(SandboxError, "reviewed runtime profile"):
            with open_runtime(docker, GPU_IMAGE, "gpu-allocator-oom", lock=GPU_APPROVAL):
                self.fail("regular GPU image admitted to the fault injection role")

    @unittest.skipUnless(PROOF_IMAGE, "requires the separately built GPU proof image")
    def test_real_allocator_oom_terminates_and_fresh_container_recovers(self):
        model, docker = self.proof_inputs()
        stopped = []
        request = Request(0, 0, 42).pack()
        before = self.device_memory_mib()
        with (self.assertRaises(Rejected) as rejected,
              open_runtime(docker, PROOF_IMAGE, "gpu-allocator-oom", lock=GPU_APPROVAL, stopped=stopped) as session):
            self.assertEqual(session[3][1:3], (0, 0))
            during = self.device_memory_mib()
            session[0].exchange(Op.INFER, Op.IMAGE, request)
        self.assertEqual(rejected.exception.reason, Failure.OOM)
        self.assertEqual(stopped, [(1, False)])
        after = self.device_memory_mib()
        self.assertLessEqual(after, before + 128)  # Allow independent desktop VRAM fluctuations.
        with open_runtime(docker, GPU_IMAGE, "gpu", model=model, lock=GPU_APPROVAL, stopped=stopped) as session:
            self.assertEqual(len(session[0].exchange(Op.INFER, Op.IMAGE, request)[METRICS.size:]), RGB_BYTES)
        self.assertEqual(stopped, [(1, False), (0, False)])
        print(f"CUDA allocator proof, device used MiB before={before}, ready={during}, after={after}", flush=True)

    def device_memory_mib(self):
        executable = (Path(os.environ["SystemRoot"]) / "System32" / "nvidia-smi.exe" if os.name == "nt"
                      else Path("/usr/bin/nvidia-smi"))
        result = subprocess.run([str(executable), "--id=0", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=True)
        return int(result.stdout.strip())

    def proof_inputs(self):
        self.assertEqual(sha256((HERE / "linux-amd64-cu126.lock.json").read_bytes()).hexdigest(), GPU_APPROVAL)
        model = Path(GPU_MODEL).absolute()
        verify_model(model)
        config = self.enterContext(TemporaryDirectory(prefix="marketpilot-stage3c-test-docker-"))
        return model, Docker(config)


if __name__ == "__main__":
    unittest.main()
