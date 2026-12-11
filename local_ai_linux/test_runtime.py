from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bundle import CUDA, HERE, verify_model, verify_wheels
from protocol import Failure, HEADER, MAX_SEED, METRICS, Op, ProtocolError, RGB_BYTES, Request, receive, send
from runtime import Rejected as FrameRejected, checked_pixels, fake_generate, serve
from supervisor import Docker, Rejected, SandboxError, UncertainStop, benchmark, gpu_hold, open_runtime


NONCE = bytes(range(16))
IMAGE = os.environ.get("MARKETPILOT_LINUX_FAKE_IMAGE")
GPU_IMAGE = os.environ.get("MARKETPILOT_LINUX_GPU_IMAGE")
GPU_MODEL = os.environ.get("MARKETPILOT_LINUX_GPU_MODEL")
GPU_APPROVAL = os.environ.get("MARKETPILOT_LINUX_GPU_APPROVAL")


class ContractTests(unittest.TestCase):
    def test_visual_request_has_exact_stage_3_framing(self):
        data = BytesIO()
        send(data, Op.INFER, NONCE, Request(1, 0, 42).pack())
        self.assertEqual(data.getvalue(), bytes.fromhex("4d5049420105000102030405060708090a0b0c0d0e0f0000000a0100000000000000002a"))
        self.assertEqual(receive(BytesIO(data.getvalue()), Op.INFER, nonce=NONCE)[2], Request(1, 0, 42).pack())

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
        self.docker = Docker(config)

    def test_20_frames_and_repeat_digest_after_verified_isolation(self):
        first = benchmark(self.docker, IMAGE, "fake")
        second = benchmark(self.docker, IMAGE, "fake")
        self.assertEqual(first["frames"], 20)
        self.assertEqual(first["output_digest"], second["output_digest"])
        self.assertGreaterEqual(first["seccomp_filters"], 2)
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
                    error = SandboxError if cancellation else TimeoutError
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
                self.assertEqual(len(stopped), 1)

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
            with (self.assertRaisesRegex(SandboxError, "canceled"),
                  open_runtime(docker, GPU_IMAGE, "gpu", model=model, lock=GPU_APPROVAL, stopped=stopped) as session):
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


if __name__ == "__main__":
    unittest.main()
