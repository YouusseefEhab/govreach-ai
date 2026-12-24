"""Canonical server-owned identities for the Stage 3D worker experiment."""

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import ClassVar

from app.creative_background import PROMPT_VERSION, RGB_SIZE
from app.product_photos import STEPS, policy_digest


DIGEST = re.compile(r"[0-9a-f]{64}")
PROTOCOL = "MPIB-v1-stage3c"
COMPOSITOR = "pillow-v1"
BOUNDARY = "stage3c-landlock"
ATTEMPT_SECONDS = 270
PHOTO_IMAGE = "sha256:76e88d9655a43e1066e97bfb4822660ac5238c6e28b087966148f4947e1ba5a3"


def _hex(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class ContainerProfile:
    image: str
    mode: str = "fake"
    model_manifest_sha256: str | None = None
    wheel_lock_sha256: str | None = None
    model_revision: str | None = None
    real_routing_enabled: ClassVar[bool] = False

    def __post_init__(self):
        if not isinstance(self.image, str) or not self.image.startswith("sha256:") or not _hex(self.image[7:]):
            raise ValueError("An exact local container image ID is required")
        model = (self.model_manifest_sha256, self.wheel_lock_sha256, self.model_revision)
        if self.mode == "fake" and model == (None, None, None):
            return
        if (self.mode != "gpu" or not all(_hex(digest) for digest in model[:2])
                or not isinstance(self.model_revision, str) or not re.fullmatch(r"[0-9a-f]{40}", self.model_revision)):
            raise ValueError("Invalid reviewed container profile")

    @property
    def digest(self):
        payload = {
            "version": f"stage3d-{self.mode}-v1", "image": self.image,
            "model_manifest_sha256": self.model_manifest_sha256, "model_revision": self.model_revision,
            "wheel_lock_sha256": self.wheel_lock_sha256, "boundary": BOUNDARY, "protocol": PROTOCOL,
            "prompt": PROMPT_VERSION, "compositor": COMPOSITOR,
            "parameters": {"size": RGB_SIZE, "frames": 1, "seed": "sha256(job UUID and profile digest) low 63 bits",
                           "attempt_seconds": ATTEMPT_SECONDS,
                           "steps": 20 if self.mode == "gpu" else 0,
                           "guidance": "7.5" if self.mode == "gpu" else None,
                           "precision": "fp16" if self.mode == "gpu" else "rgb8",
                           "safety_checker_required": self.mode == "gpu"},
        }
        if self.mode == "gpu" and self.image == PHOTO_IMAGE:
            payload.update(version="product-photo-v1", protocol="MPIB-v1-signed-direction", prompt=policy_digest(),
                           compositor="raw-first-v1",
                           pillow_linux_wheel="2aafa1016a6652f0a68d6e5a49ccc2e86c799bc874394e5bd40ad5eee0b75379",
                           pillow_windows_wheel="159803db7910d081132da1abf9feb8fa2b6fed8012eedf0659c0d063457d9873")
            payload["parameters"].update(steps=STEPS, batch=1)
        return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()

    def verify_gpu_candidate(self, *, approved_digest, verified_manifest, verified_wheel_lock):
        """Compare bytes already verified by the offline bundle tooling to independent approval."""
        if (self.mode != "gpu" or not _hex(approved_digest) or self.digest != approved_digest
                or not isinstance(verified_manifest, bytes) or not isinstance(verified_wheel_lock, bytes)
                or sha256(verified_manifest).hexdigest() != self.model_manifest_sha256
                or sha256(verified_wheel_lock).hexdigest() != self.wheel_lock_sha256):
            raise ValueError("Unapproved real container profile")
        try:
            revision = json.loads(verified_manifest)["revision"]
        except (ValueError, TypeError, KeyError):
            raise ValueError("Invalid verified model manifest") from None
        if revision != self.model_revision:
            raise ValueError("Unapproved model revision")
        return self.digest


# Stage 4B.3 hardware candidate. A separate approval must attest to the full
# profile digest after the offline bundle and image-level audits are complete.
SCANNED_PARENT = ContainerProfile(
    image="sha256:903e3579041eca57725088239686dda703d0adeaa5db29fa32bee81bca5dcb68",
    mode="gpu",
    model_manifest_sha256="999f1489ec3e42ce17d4217161b2dbf9f26c7169b632a7470cfdff0858a98038",
    wheel_lock_sha256="5d71b9f803d7b922147c35c635d3d6c801d472e52595a8bd7953ab2f1dcbdbf8",
    model_revision="451f4fe16113bff5a5d2269ed5ad43b0592e9a14",
)

REAL_CONTAINER_CANDIDATE = ContainerProfile(
    image=PHOTO_IMAGE, mode="gpu", model_manifest_sha256=SCANNED_PARENT.model_manifest_sha256,
    wheel_lock_sha256=SCANNED_PARENT.wheel_lock_sha256, model_revision=SCANNED_PARENT.model_revision,
)


@dataclass(frozen=True, slots=True)
class ReviewedGpuTest:
    """An explicit test-scope approval and the identity of one disposable cluster."""

    approved_digest: str
    system_id: str
    port: int
    manifest: bytes
    wheel_lock: bytes

    def __post_init__(self):
        self.require_profile(REAL_CONTAINER_CANDIDATE)
        if (not isinstance(self.system_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", self.system_id)
                or type(self.port) is not int or not 1024 <= self.port <= 65535 or self.port == 5432):
            raise ValueError("An explicit disposable PostgreSQL cluster is required")

    def require_profile(self, profile):
        if type(profile) is not ContainerProfile or profile != REAL_CONTAINER_CANDIDATE:
            raise ValueError("Unapproved real container profile")
        return profile.verify_gpu_candidate(
            approved_digest=self.approved_digest, verified_manifest=self.manifest, verified_wheel_lock=self.wheel_lock,
        )
