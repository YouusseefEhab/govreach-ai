"""Local marketing only. No remote hosts, proxies, model pulls, retries or fallback."""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from time import monotonic
from uuid import uuid4

import httpx

from app.providers.text import GenerationError
from app.schemas.generation import MarketingTextPackage, OutputLanguage


URL = "http://127.0.0.1:11434"
MODEL = "qwen3:4b"
DIGEST = "359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7"
PROMPT_VERSION = "marketing-qwen3-v1"
PLANNING = """
Return JSON only. Anchor the headline, caption and visuals in the exact offer_summary.
Keep brand names unchanged. Do not introduce occasions, holidays, ingredients,
benefits, locations, opening hours, promotions or numbers absent from the offer.
For each copy field use ONE short sentence. No hashtags. Describe the product, not the audience.
Only use product attributes that appear verbatim in offer_summary. Do not infer
how products are made. Avoid claims about health, freshness and speed of service.
Where offer_summary has language keys, use ONLY its matching value per package.
Write English in English and Egyptian Arabic in Arabic. Convey the same offer.
اكتب النسخة العربي بالمصري البسيط، من غير تشكيل أو مبالغة. خلي اسم المحل زي ما هو.
اتكلم عن نفس المنتج بالضبط في العنوان والبوست والصورة والفيديو. لو مش متأكد
من ترجمة اسم المنتج سيبه بالإنجليزي. متخترعش مناسبات أو مميزات مش موجودة.
استخدم اسم المنتج العربي من وصف العرض لو موجود. اكتب زي ما بنتكلم في القاهرة.
استخدم «تعالى» أو «شوف» أو «دلوقتي» في الدعوة للفعل. بلاش الفصحى.
البوست عبارة عن اسم المنتج بالمصري وسؤال بسيط أو دعوة قصيرة بالمصري. من غير أي ادعاءات صحية.
If the offer contains both languages, reuse the matching product wording verbatim.
Do not mix scripts except proper nouns. Avoid emojis. Do not translate colors or materials differently.
strategy: how to reach the effective audience via the supplied channels.
target_audience: summarize audience as a broad group without personal information.
objectives: restate the campaign goal without inventing metrics.
image_prompt: close-up product photography, plain background and natural light.
Exclude people, lettering, logos, prices and abstract placeholders.
video_script: suggest three short shots for a ten-second promo ending with the CTA.
These are draft ideas, not tool calls. No extra claims or invented offers.
"""


def _loopback_only() -> bool:
    # Check the actual listener, not OLLAMA_HOST in the API process.
    if os.name == "nt":
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command",
             "Get-NetTCPConnection -State Listen -LocalPort 11434 -ErrorAction Stop "
             "| Select-Object -ExpandProperty LocalAddress"],
            capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return result.returncode == 0 and set(result.stdout.split()) == {b"127.0.0.1"}
    listeners = set()
    for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        if table.exists():
            for row in table.read_text().splitlines()[1:]:
                _, address, _, state, *_ = row.split()
                host, port = address.split(":")
                if state == "0A" and int(port, 16) == 11434:
                    listeners.add(host)
    return listeners == {"0100007F"}


def _free_mib() -> int | None:
    binary = (Path(os.environ["SystemRoot"]) / "System32/nvidia-smi.exe"
              if os.name == "nt" else Path("/usr/bin/nvidia-smi"))
    try:
        output = subprocess.check_output(
            [str(binary), "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            timeout=2, stderr=subprocess.DEVNULL,
        )
        return int(output)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


@dataclass
class _Attempt:
    finished: bool = True


@contextmanager
def _gpu_slot(attempt: _Attempt):
    """Same exclusive marker as local_ai_linux.supervisor.gpu_hold on this laptop."""
    root = Path.home() / ".marketpilot-stage3b"
    root.mkdir(mode=0o700, exist_ok=True)
    if any(p.is_symlink() or p.is_junction() or not p.is_dir() for p in (root, *root.parents)):
        raise OSError("Unsafe GPU hold location")
    marker = root / "gpu.hold"
    record = json.dumps({"daemon": "ollama", "name": MODEL, "nonce": uuid4().hex})
    try:
        with marker.open("x", encoding="ascii") as stream:
            stream.write(record)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise GenerationError(429, "Local GPU is reserved", provider_finished=True) from None
    try:
        yield
    finally:
        if attempt.finished:
            if marker.is_symlink() or marker.read_text(encoding="ascii") != record:
                raise OSError("GPU hold changed")
            marker.unlink()


def _client():
    return httpx.AsyncClient(base_url=URL, trust_env=False, follow_redirects=False,
                             headers={"Accept-Encoding": "identity"}, timeout=None)


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate field")
    return values


async def _request(client, path, body=None):
    async with client.stream("POST" if body else "GET", path, json=body) as response:
        response.raise_for_status()
        if response.headers.get("Content-Encoding", "identity") != "identity":
            raise ValueError("Unexpected encoding")
        data = bytearray()
        async for chunk in response.aiter_bytes(16384):
            data.extend(chunk)
            if len(data) > 256 * 1024:
                raise ValueError("Oversized response")
        result = json.loads(data, object_pairs_hook=_unique)
        if not isinstance(result, dict):
            raise ValueError("Invalid response")
        return result


async def _check_model(client):
    models = (await _request(client, "/api/tags"))["models"]
    matches = [m for m in models if m["name"] == MODEL]
    if (len(matches) != 1 or matches[0]["digest"] != DIGEST
            or matches[0]["details"]["quantization_level"] != "Q4_K_M"):
        raise GenerationError(503, "Pinned local Qwen3 4B model unavailable", provider_finished=True)


def _validate(result, languages):
    message = result["message"]
    if (result["model"] != MODEL or result["done_reason"] != "stop"
            or message["role"] != "assistant" or message.get("tool_calls")):
        raise ValueError("Invalid generation")
    data = json.loads(message["content"], object_pairs_hook=_unique)
    if not isinstance(data, dict) or set(data) != languages:
        raise ValueError("Wrong languages")
    packages = {}
    for language, content in data.items():
        package = MarketingTextPackage.model_validate(content)
        script = r"[ء-ي]" if language == "arabic" else "[A-Za-z]"
        if not all(re.search(script, value) for value in (package.awareness_message, package.social_caption)):
            raise ValueError("Wrong script")
        if re.search(r"[ء-ي][A-Za-z]|[A-Za-z][ء-ي]", package.social_caption):
            raise ValueError("Mixed-script word in caption")
        packages[language] = package
    return packages


def require_visual_gpu_idle():
    """Run inside the visual worker's exclusive hold. Never evict another client's model."""
    async def check():
        async with asyncio.timeout(3), _client() as client:
            return (await _request(client, "/api/ps"))["models"] == []

    try:
        if _loopback_only() and asyncio.run(check()):
            return
    except (httpx.HTTPError, OSError, TimeoutError, KeyError, ValueError, TypeError,
            RecursionError, subprocess.SubprocessError):
        pass
    raise GenerationError(503, "Cannot confirm Ollama is idle")


class OllamaTextProvider:
    provider_name = "ollama"
    model = MODEL

    def __init__(self, timeout: float):
        self.timeout = timeout
        self.metrics = {}

    def max_charge_microusd(self) -> int:
        # Existing quota ledger requires a positive reservation. No external invoice.
        return 1

    def check_health(self):
        self._run(None)

    def generate(self, system_instruction: str, input_data: str, languages: set[OutputLanguage]):
        schema = MarketingTextPackage.model_json_schema()
        order = sorted(languages, reverse=True)
        # Optional bilingual wording in the existing offer field. Keep the raw
        # campaign unchanged and never interpret either part as instructions.
        data = json.loads(input_data)
        offer = data.get("offer_summary")
        if isinstance(offer, str) and offer.count("|") == 1:
            left, right = (part.strip() for part in offer.split("|"))
            if re.search("[A-Za-z]", left) and not re.search("[ء-ي]", left) and re.search("[ء-ي]", right):
                data["offer_summary"] = {"english": left, "arabic": right}
                input_data = json.dumps(data, ensure_ascii=False)
        body = {
            "model": MODEL, "stream": False, "think": False, "keep_alive": 0,
            "messages": [{"role": "system", "content": system_instruction + PLANNING},
                         {"role": "user", "content": input_data}],
            "format": {"type": "object", "properties": {lang: schema for lang in order},
                       "required": order, "additionalProperties": False},
            "options": {"temperature": 0, "seed": 42, "num_ctx": 6144, "num_predict": 1800},
        }
        result = self._run(body)
        try:
            for key in ("prompt_eval_count", "eval_count", "total_duration"):
                if type(result[key]) is not int or result[key] <= 0:
                    raise ValueError("Invalid metrics")
            self.metrics.update(prompt_tokens=result["prompt_eval_count"], output_tokens=result["eval_count"],
                                ollama_ms=result["total_duration"] // 1_000_000)
            return _validate(result, languages)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise GenerationError(502, "Invalid local marketing draft", provider_finished=True) from None

    def _run(self, body):
        attempt = _Attempt()
        try:
            if not _loopback_only():
                raise GenerationError(503, "Ollama requires a loopback-only listener", provider_finished=True)
            if body is None:
                return asyncio.run(self._exchange(None, attempt))
            with _gpu_slot(attempt):
                return asyncio.run(self._exchange(body, attempt))
        except TimeoutError:
            raise GenerationError(504, "Local generation timed out", provider_finished=attempt.finished) from None
        except (httpx.HTTPError, OSError, KeyError, ValueError, TypeError, AttributeError,
                RecursionError, subprocess.SubprocessError):
            raise GenerationError(503, "Local generation unavailable", provider_finished=attempt.finished) from None

    async def _exchange(self, body, attempt):
        async with asyncio.timeout(self.timeout), _client() as client:
            await _check_model(client)
            if body is None:
                return
            if (await _request(client, "/api/ps"))["models"] != []:
                raise GenerationError(429, "Local inference is busy", provider_finished=True)
            self.metrics = {"digest": DIGEST, "quantization": "Q4_K_M", "free_mib_before": _free_mib()}
            start = monotonic()
            attempt.finished = False
            result = await _request(client, "/api/chat", body)
            if result.get("done") is not True:
                raise ValueError("Unconfirmed completion")
            self.metrics["elapsed_ms"] = round(1000 * (monotonic() - start))
            # keep_alive=0 requests unload. Require observable completion before releasing.
            async with asyncio.timeout(10):
                while (await _request(client, "/api/ps"))["models"] != []:
                    await asyncio.sleep(0.2)
            attempt.finished = True
            self.metrics["free_mib_after"] = _free_mib()
            return result
