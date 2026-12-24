"""Stage 3 MPIB v1 framing. A Linux PROVED body adds two fixed security fields."""

from dataclasses import dataclass
from enum import IntEnum
import struct


RGB_SIZE = (512, 512)
RGB_BYTES = 512 * 512 * 3
HEADER = struct.Struct("!4sBB16sI")
REQUEST = struct.Struct("!BBQ")
PHOTO = struct.Struct("!Q350s")
METRICS = struct.Struct("!4Q")  # ms, allocated VRAM, reserved VRAM, sampled total device usage
SECURITY = struct.Struct("!BBB")  # seccomp filter count, AppArmor confined flag, Landlock ABI
MAX_SEED = (1 << 63) - 1


class Op(IntEnum):
    PROBE = 1
    PROVED = 2
    LOAD = 3
    READY = 4
    INFER = 5
    IMAGE = 6
    ERROR = 7
    STOP = 8
    HELLO = 9
    BOOTED = 10
    PHOTO = 11


class Failure(IntEnum):
    PROBE = 1
    LOAD = 2
    CHECKER = 3
    REJECTED = 4
    OOM = 5
    INFERENCE = 6


SIZES = {
    Op.PROBE: 0, Op.PROVED: SECURITY.size, Op.LOAD: 0, Op.READY: METRICS.size,
    Op.INFER: REQUEST.size, Op.PHOTO: PHOTO.size, Op.IMAGE: METRICS.size + RGB_BYTES,
    Op.ERROR: 1, Op.STOP: 0, Op.HELLO: 0, Op.BOOTED: 0,
}


class ProtocolError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Request:
    subject: int
    palette: int
    seed: int

    def pack(self):
        if (type(self.subject) is not int or self.subject not in (0, 1)
                or type(self.palette) is not int or self.palette not in (0, 1)
                or (self.subject >= 16 and self.palette != 0)
                or type(self.seed) is not int or not 0 <= self.seed <= MAX_SEED):
            raise ProtocolError("Invalid visual category or seed")
        return REQUEST.pack(self.subject, self.palette, self.seed)


def read_exact(pipe, size):
    result = bytearray()
    while len(result) < size:
        block = pipe.read(size - len(result))
        if not block:
            raise ProtocolError("Truncated runtime frame")
        result.extend(block)
    return bytes(result)


def receive(pipe, *allowed, nonce=None):
    magic, version, op, actual_nonce, size = HEADER.unpack(read_exact(pipe, HEADER.size))
    if (magic != b"MPIB" or version != 1 or op not in allowed or size != SIZES.get(op)
            or actual_nonce == bytes(16) or (nonce is not None and nonce != actual_nonce)):
        raise ProtocolError("Invalid runtime frame")
    return Op(op), actual_nonce, read_exact(pipe, size)


def send(pipe, op, nonce, data=b""):
    if len(nonce) != 16 or nonce == bytes(16) or len(data) != SIZES[op]:
        raise ProtocolError("Invalid outgoing runtime frame")
    for part in (HEADER.pack(b"MPIB", 1, op, nonce, len(data)), data):
        pending = memoryview(part)
        while pending:
            written = pipe.write(pending)
            if not written:
                raise ProtocolError("Truncated runtime write")
            pending = pending[written:]
    pipe.flush()


def visual_prompt(request):
    request.pack()
    subjects = ("abstract still life with simple geometric forms", "generic ceramic coffee cup on a cafe table")
    palettes = ("muted cool blue palette", "muted warm amber palette")
    return (f"Background only, {subjects[request.subject]}, {palettes[request.palette]}, "
            "soft lighting, open space for an overlay, without lettering or logos.",
            "text, letters, numerals, labels, logos, trademarks, watermarks, people")
