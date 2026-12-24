"""Regression for GHSA-rr9w-vmjp-9cg9. Never test the unverified binary."""

import subprocess
import sys

import pytest

from scripts import pillow_backport


def test_unverified_module_is_refused(monkeypatch):
    monkeypatch.setattr(pillow_backport, "NATIVE", {"windows": "0"*64, "linux": "0"*64})
    with pytest.raises(ValueError, match="SHA-256"):
        pillow_backport.verify_installed()


def test_signed_imagemath_matches_upstream_correction():
    pillow_backport.verify_installed()
    subprocess.run([sys.executable, "-IB", "-c", """
from PIL import Image, ImageMath
from operator import truediv, mod

low = -(2**31)
for op, expected in [(truediv, [low, 0, -3, 3]), (mod, [0, 0, 0, 1])]:
    a = Image.new("I", (4, 1))
    b = Image.new("I", (4, 1))
    a.putdata([low, 1, 3, 7])
    b.putdata([-1, 0, -1, 2])
    output = ImageMath.lambda_eval(lambda x: op(x["a"], x["b"]), a=a, b=b)
    if output.mode != "I" or [output.getpixel((i, 0)) for i in range(4)] != expected:
        raise ValueError("ImageMath regression")
"""], check=True, timeout=15)
