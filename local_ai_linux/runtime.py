"""One isolated, offline runtime. stdout contains only bounded protocol frames."""

import os
from pathlib import Path
import sys
from time import perf_counter, sleep

if __package__:
    from .boundary import prove_boundary
    from .bundle import verify_model
    from .protocol import Failure, METRICS, Op, PHOTO, REQUEST, RGB_BYTES, RGB_SIZE, SECURITY, Request, receive, send
else:
    # -I excludes the script directory. Reintroduce only read-only application code.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from boundary import prove_boundary
    from bundle import verify_model
    from protocol import Failure, METRICS, Op, PHOTO, REQUEST, RGB_BYTES, RGB_SIZE, SECURITY, Request, receive, send


FAKE_MODES = frozenset({"fake", "fake-stall", "fake-crash", "fake-oom", "fake-cgroup-oom", "fake-checker", "fake-reject"})
CHECKER_PROOFS = frozenset({"gpu-checker-positive", "gpu-checker-error", "gpu-checker-missing"})
PROOF_MODES = CHECKER_PROOFS | {"gpu-allocator-oom"}
MODEL_MODES = CHECKER_PROOFS | {"gpu"}
GPU_MODES = PROOF_MODES | {"gpu", "gpu-probe", "device-probe"}
MODES = FAKE_MODES | GPU_MODES


class Rejected(RuntimeError):
    def __init__(self, reason):
        self.reason = reason


def checker_decision(flags):
    if type(flags) is not list or len(flags) != 1 or type(flags[0]) is not bool:
        raise Rejected(Failure.CHECKER)
    return flags[0]


def checked_pixels(result):
    if checker_decision(result.nsfw_content_detected):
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


def load_cuda(allocator_limit):
    if not Path("/opt/dependencies").is_dir():
        raise Rejected(Failure.LOAD)
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    sys.path.insert(0, "/opt/dependencies")  # .pth from installed wheels is never executed.
    import torch

    if not torch.cuda.is_available() or torch.cuda.device_count() != 1 or torch.version.cuda != "12.6":
        raise Rejected(Failure.LOAD)
    free, total = torch.cuda.mem_get_info(0)
    if free < allocator_limit or not 0 < allocator_limit < total:
        raise Rejected(Failure.LOAD)
    torch.cuda.set_per_process_memory_fraction(allocator_limit / total, 0)
    return torch


def cuda_memory(torch):
    free, total = torch.cuda.mem_get_info(0)
    return torch.cuda.max_memory_allocated(0), torch.cuda.max_memory_reserved(0), total - free


class CheckerGate:
    def __init__(self, pipeline, checker_type, oom_type):
        checker = pipeline.safety_checker
        if type(checker) is not checker_type or pipeline.feature_extractor is None:
            raise Rejected(Failure.CHECKER)
        self.pipeline, self.checker = pipeline, checker
        self.calls = 0
        self.completed = False
        forward = checker.forward

        def guarded_forward(*args, **kwargs):
            self.calls += 1
            if self.calls != 1:
                self.completed = False
                raise Rejected(Failure.CHECKER)
            try:
                result = forward(*args, **kwargs)
            except oom_type:
                raise
            except Exception:
                raise Rejected(Failure.CHECKER) from None
            if type(result) is not tuple or len(result) != 2:
                raise Rejected(Failure.CHECKER)
            if checker_decision(result[1]):
                raise Rejected(Failure.REJECTED)
            self.completed = True
            return result

        checker.forward = guarded_forward

    def begin(self):
        if self.pipeline.safety_checker is not self.checker or self.pipeline.feature_extractor is None:
            raise Rejected(Failure.CHECKER)
        self.calls = 0
        self.completed = False

    def pixels(self, result):
        if not self.completed:
            raise Rejected(Failure.CHECKER)
        self.completed = False
        return checked_pixels(result)


class Diffusion:
    def __init__(self):
        model = Path("/model")
        verify_model(model)
        torch = self.torch = load_cuda(4 * 1024**3)
        from diffusers import StableDiffusionPipeline
        from diffusers.pipelines.stable_diffusion.safety_checker import StableDiffusionSafetyChecker

        self.pipeline = StableDiffusionPipeline.from_pretrained(
            str(model), torch_dtype=torch.float16, local_files_only=True, use_safetensors=True,
            trust_remote_code=False, requires_safety_checker=True,
        )
        self.gate = CheckerGate(self.pipeline, StableDiffusionSafetyChecker, torch.OutOfMemoryError)
        self.pipeline.enable_model_cpu_offload()
        self.pipeline.vae.enable_slicing()

    def memory(self):
        return cuda_memory(self.torch)

    def generate(self, direction, seed):
        torch = self.torch
        torch.cuda.reset_peak_memory_stats(0)
        peak = self.memory()[2]
        self.gate.begin()

        def sample(_pipeline, _step, _timestep, values):
            nonlocal peak
            peak = max(peak, self.memory()[2])
            return values

        # The reviewed product image adds this read-only module to /opt/marketpilot.
        # Validate the bounded signed direction again inside the sandbox.
        from product_photos import NEGATIVE, STEPS, validate_direction
        positive, negative = validate_direction(direction), NEGATIVE
        tokenizer = self.pipeline.tokenizer
        if any(len(tokenizer(text, truncation=False).input_ids) > 77 for text in (positive, negative)):
            raise Rejected(Failure.INFERENCE)
        with torch.inference_mode():
            result = self.pipeline(prompt=positive, negative_prompt=negative, width=512, height=512,
                                   num_inference_steps=STEPS, guidance_scale=7.5, num_images_per_prompt=1,
                                   generator=torch.Generator(device="cpu").manual_seed(seed),
                                   callback_on_step_end=sample)
        torch.cuda.synchronize()
        pixels = self.gate.pixels(result)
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


def load_provider(mode):
    if mode in PROOF_MODES:
        # The proof module is packaged exclusively in the separately labelled proof image.
        from hardware_proofs import load_proof

        return load_proof(mode, Diffusion, load_cuda, cuda_memory)
    return Diffusion() if mode == "gpu" else None


def serve(source, destination, mode):
    if mode not in MODES:
        return 1
    _, nonce, _ = receive(source, Op.HELLO)
    send(destination, Op.BOOTED, nonce)
    _, nonce, _ = receive(source, Op.PROBE)
    try:
        evidence = prove_boundary(gpu=mode in GPU_MODES, model=mode in MODEL_MODES)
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
        provider = load_provider(mode)
        resources = provider.memory() if provider else (0, 0, 0)
    except Rejected as error:
        send(destination, Op.ERROR, nonce, bytes([error.reason]))
        return 1
    except Exception:
        send(destination, Op.ERROR, nonce, bytes([Failure.LOAD]))
        return 1
    send(destination, Op.READY, nonce, METRICS.pack(round((perf_counter() - start) * 1000), *resources))
    for index in range(21):
        if mode == "gpu":
            allowed = (Op.PHOTO, Op.STOP) if index == 0 else (Op.STOP,)
        else:
            allowed = (Op.STOP,) if index == 20 else (Op.INFER, Op.STOP)
        op, nonce, raw = receive(source, *allowed)
        if op is Op.STOP:
            send(destination, Op.STOP, nonce)
            return 0
        start = perf_counter()
        try:
            if op == Op.PHOTO:
                seed, padded = PHOTO.unpack(raw)
                if mode != "gpu" or provider is None or seed >= 2**63:
                    raise Rejected(Failure.INFERENCE)
                pixels, resources = provider.generate(padded.rstrip(b"\0").decode("ascii"), seed)
            else:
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
