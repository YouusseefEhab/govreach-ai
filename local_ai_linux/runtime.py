"""One isolated, offline runtime. stdout contains only bounded protocol frames."""

import os
from pathlib import Path
import sys
from time import perf_counter, sleep

# -I excludes the script directory. Reintroduce only the read-only application code.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from boundary import prove_boundary
from bundle import verify_model
from protocol import Failure, METRICS, Op, REQUEST, RGB_BYTES, RGB_SIZE, SECURITY, Request, receive, send, visual_prompt


FAKE_MODES = frozenset({"fake", "fake-stall", "fake-crash", "fake-oom", "fake-cgroup-oom", "fake-checker", "fake-reject"})
GPU_MODES = frozenset({"gpu", "gpu-probe", "device-probe"})
MODES = FAKE_MODES | GPU_MODES


class Rejected(RuntimeError):
    def __init__(self, reason):
        self.reason = reason


def checked_pixels(result):
    flags = result.nsfw_content_detected
    if type(flags) is not list or len(flags) != 1 or type(flags[0]) is not bool:
        raise Rejected(Failure.CHECKER)
    if flags[0]:
        raise Rejected(Failure.REJECTED)
    if type(result.images) is not list or len(result.images) != 1:
        raise Rejected(Failure.INFERENCE)
    frame = result.images[0]
    if frame.mode != "RGB" or frame.size != RGB_SIZE:
        raise Rejected(Failure.INFERENCE)
    pixels = frame.tobytes()
    if type(pixels) is not bytes or len(pixels) != RGB_BYTES:
        raise Rejected(Failure.INFERENCE)
    return pixels


class Diffusion:
    def __init__(self):
        model = Path("/model")
        verify_model(model)
        if not Path("/opt/dependencies").is_dir():
            raise Rejected(Failure.LOAD)
        os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
        sys.path.insert(0, "/opt/dependencies")  # .pth from installed wheels is never executed.
        import torch
        from diffusers import StableDiffusionPipeline
        from diffusers.pipelines.stable_diffusion.safety_checker import StableDiffusionSafetyChecker

        self.torch = torch
        if not torch.cuda.is_available() or torch.cuda.device_count() != 1 or torch.version.cuda != "12.6":
            raise Rejected(Failure.LOAD)
        free, total = torch.cuda.mem_get_info(0)
        if free < 4 * 1024**3:
            raise Rejected(Failure.LOAD)
        torch.cuda.set_per_process_memory_fraction(min(1, 4 * 1024**3 / total), 0)
        self.pipeline = StableDiffusionPipeline.from_pretrained(
            str(model), torch_dtype=torch.float16, local_files_only=True, use_safetensors=True,
            trust_remote_code=False, requires_safety_checker=True,
        )
        checker = self.pipeline.safety_checker
        if type(checker) is not StableDiffusionSafetyChecker or self.pipeline.feature_extractor is None:
            raise Rejected(Failure.CHECKER)
        self.checker_calls = 0
        forward = checker.forward

        def checked_forward(*args, **kwargs):
            try:
                result = forward(*args, **kwargs)
            except torch.OutOfMemoryError:
                raise
            except Exception:
                raise Rejected(Failure.CHECKER) from None
            self.checker_calls += 1
            return result

        checker.forward = checked_forward
        self.pipeline.enable_model_cpu_offload()
        self.pipeline.vae.enable_slicing()

    def memory(self):
        free, total = self.torch.cuda.mem_get_info(0)
        return self.torch.cuda.max_memory_allocated(0), self.torch.cuda.max_memory_reserved(0), total - free

    def generate(self, request):
        torch = self.torch
        torch.cuda.reset_peak_memory_stats(0)
        peak = self.memory()[2]
        self.checker_calls = 0

        def sample(_pipeline, _step, _timestep, values):
            nonlocal peak
            peak = max(peak, self.memory()[2])
            return values

        positive, negative = visual_prompt(request)
        with torch.inference_mode():
            result = self.pipeline(prompt=positive, negative_prompt=negative, width=512, height=512,
                                   num_inference_steps=20, guidance_scale=7.5, num_images_per_prompt=1,
                                   generator=torch.Generator(device="cpu").manual_seed(request.seed),
                                   callback_on_step_end=sample)
        torch.cuda.synchronize()
        if self.checker_calls != 1:
            raise Rejected(Failure.CHECKER)
        pixels = checked_pixels(result)
        allocated, reserved, used = self.memory()
        return pixels, (allocated, reserved, max(peak, used))


def fake_generate(request, mode):
    request.pack()
    if mode == "fake-stall":
        sleep(60)
    if mode == "fake-crash":
        os._exit(22)
    if mode == "fake-cgroup-oom":
        memory = bytearray(384 * 1024**2)
        for page in range(0, len(memory), 4096):
            memory[page] = 1
        raise RuntimeError("Expected cgroup memory termination")
    failures = {"fake-oom": Failure.OOM, "fake-checker": Failure.CHECKER, "fake-reject": Failure.REJECTED}
    if mode in failures:
        raise Rejected(failures[mode])
    value = (request.seed + 91 * request.palette + 29 * request.subject) % 255
    return bytes((value, 140, 200)) * (512 * 512), (0, 0, 0)


def serve(source, destination, mode):
    if mode not in MODES:
        return 1
    _, nonce, _ = receive(source, Op.HELLO)
    send(destination, Op.BOOTED, nonce)
    _, nonce, _ = receive(source, Op.PROBE)
    try:
        evidence = prove_boundary(gpu=mode in GPU_MODES, model=mode == "gpu")
    except (OSError, RuntimeError, ValueError, KeyError):
        send(destination, Op.ERROR, nonce, bytes([Failure.PROBE]))
        return 1
    send(destination, Op.PROVED, nonce, SECURITY.pack(*evidence))
    if mode in {"gpu-probe", "device-probe"}:
        _, nonce, _ = receive(source, Op.STOP)
        send(destination, Op.STOP, nonce)
        return 0
    _, nonce, _ = receive(source, Op.LOAD)
    start = perf_counter()
    try:
        provider = Diffusion() if mode == "gpu" else None
        resources = provider.memory() if provider else (0, 0, 0)
    except Rejected as error:
        send(destination, Op.ERROR, nonce, bytes([error.reason]))
        return 1
    except Exception:
        send(destination, Op.ERROR, nonce, bytes([Failure.LOAD]))
        return 1
    send(destination, Op.READY, nonce, METRICS.pack(round((perf_counter() - start) * 1000), *resources))
    for index in range(21):
        allowed = (Op.STOP,) if index == 20 else (Op.INFER, Op.STOP)
        op, nonce, raw = receive(source, *allowed)
        if op is Op.STOP:
            send(destination, Op.STOP, nonce)
            return 0
        start = perf_counter()
        try:
            request = Request(*REQUEST.unpack(raw))
            request.pack()
            pixels, resources = provider.generate(request) if provider else fake_generate(request, mode)
        except Rejected as error:
            send(destination, Op.ERROR, nonce, bytes([error.reason]))
            return 1
        except Exception as error:
            reason = Failure.OOM if provider and isinstance(error, provider.torch.OutOfMemoryError) else Failure.INFERENCE
            send(destination, Op.ERROR, nonce, bytes([reason]))
            return 1
        send(destination, Op.IMAGE, nonce, METRICS.pack(round((perf_counter() - start) * 1000), *resources) + pixels)
    return 1


if __name__ == "__main__":
    raise SystemExit(serve(sys.stdin.buffer, sys.stdout.buffer, sys.argv[1]))
