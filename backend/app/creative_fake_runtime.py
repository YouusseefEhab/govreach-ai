"""Stage 2 test runtime. The wire input is nine bytes and no campaign data."""

import sys


def main() -> int:
    request = sys.stdin.buffer.read(10)
    if len(request) != 9 or request[0] not in (0, 1):
        return 1
    shade = request[-1] % 64
    red, green, blue = (180, 210, 255) if request[0] == 0 else (255, 210, 180)
    row = bytes((shade, green, blue)) * 128 + bytes((red, green, blue)) * 384
    sys.stdout.buffer.write(row * 512)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
