"""Faults for the dedicated synthetic proof image. No input or safety overrides in the runtime image."""


MIB = 1024**2


class AllocatorProof:
    def __init__(self, load_cuda, cuda_memory):
        self.torch = load_cuda(64 * MIB)
        self.measure = cuda_memory

    def memory(self):
        return self.measure(self.torch)

    def generate(self, _request):
        torch = self.torch
        if torch.cuda.memory_reserved(0) or torch.cuda.memory_allocated(0):
            raise RuntimeError("The allocator proof requires an empty CUDA allocator")
        try:
            # One request above the 64 MiB allocator cap, without a kernel or any tensor fill.
            torch.empty(96 * MIB, dtype=torch.uint8, device="cuda:0")
        except torch.OutOfMemoryError:
            if torch.cuda.memory_reserved(0) or torch.cuda.memory_allocated(0):
                raise RuntimeError("The rejected allocation unexpectedly consumed CUDA allocator memory") from None
            raise
        raise RuntimeError("The CUDA caching allocator did not enforce the proof cap")


def load_proof(mode, diffusion, load_cuda, cuda_memory):
    if mode == "gpu-allocator-oom":
        return AllocatorProof(load_cuda, cuda_memory)

    provider = diffusion()
    checker = provider.gate.checker
    if mode == "gpu-checker-missing":
        provider.pipeline.safety_checker = None
    elif mode == "gpu-checker-error":
        def projection_error(_features):
            raise RuntimeError("Synthetic checker component failure")

        checker.visual_projection.forward = projection_error
    elif mode == "gpu-checker-positive":
        def positive_features(features):
            # Inject a pinned concept vector after CLIP vision inference. The real
            # checker still computes its similarity scores and rejection decision.
            index = int(checker.concept_embeds_weights.argmin().item())
            return checker.concept_embeds[index:index + 1].to(device=features.device, dtype=features.dtype)

        checker.visual_projection.forward = positive_features
    else:
        raise ValueError("Unknown bounded proof mode")
    return provider
