"""OCR through OpenRouter: Mistral OCR reads the page, DeepSeek V4.1 Flash structures it.

One request per document. OpenRouter's file-parser plugin runs Mistral OCR on the PDF and
passes the text to the model; the response also carries that OCR text (as an annotation),
so a single call returns both the raw text and, when a schema is given, structured JSON.

- The API key is read from the OPENROUTER_API_KEY environment variable, loaded from `.env`
  if present. It is never printed or written anywhere.
- Results are cached in `.cache/ocr/`, keyed by the file's contents and the exact request, so
  re-running on the same document is free and gives the same answer. Set
  BOOKKEEPING_OCR_CACHE=0 to bypass the cache.
- Images (PNG, JPG) are converted to a one-page PDF first, because Mistral OCR runs on PDFs.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import httpx
from dotenv import find_dotenv, load_dotenv
from PIL import Image

API_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL = "deepseek/deepseek-v4.1-flash"
PROVIDER = "coreweave"  # pinned: $0.13 / $0.59 per million tokens, the price quoted to Go Fig
OCR_ENGINE = "mistral-ocr"  # $2 per 1,000 pages
CACHE_VERSION = 1
CACHE_DIR = Path(".cache/ocr")
ATTEMPTS = 3


class OcrUnavailableError(RuntimeError):
    """OCR is needed but OpenRouter can't be used (no API key, or the service keeps failing)."""


@dataclass
class OcrResult:
    text: str  # what Mistral OCR read, as markdown
    data: dict | None  # the structured fields, when a schema was requested
    cost: Decimal  # USD reported by OpenRouter; 0 when served from the cache
    seconds: float
    cached: bool


@dataclass
class _Ledger:
    """Running totals, so a command can report what its OCR cost."""

    documents: int = 0
    cached: int = 0
    cost: Decimal = Decimal(0)

    def summary(self) -> str:
        fresh = self.documents - self.cached
        return f"OCR: {self.documents} document(s), {fresh} sent to OpenRouter, ${self.cost:.4f}"


ledger = _Ledger()


def api_key() -> str:
    load_dotenv(find_dotenv(usecwd=True))
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise OcrUnavailableError(
            "This document needs OCR, which runs through OpenRouter, but OPENROUTER_API_KEY is not set. "
            "Add it to a .env file in the project folder (OPENROUTER_API_KEY=...) and try again."
        )
    return key


def as_pdf(path: Path) -> bytes:
    if path.suffix.lower() == ".pdf":
        return path.read_bytes()
    buffer = io.BytesIO()
    Image.open(path).convert("RGB").save(buffer, format="PDF")
    return buffer.getvalue()


_RENDER_LOCK = threading.Lock()  # pdfium (behind pdfplumber's to_image) is not thread-safe


def page_image_png(path: Path, dpi: int = 150) -> bytes:
    """The first page as a grayscale PNG, for prompts that also show the model the image."""
    if path.suffix.lower() == ".pdf":
        import pdfplumber

        with _RENDER_LOCK, pdfplumber.open(path) as pdf:
            image = pdf.pages[0].to_image(resolution=dpi).original.convert("L")
    else:
        image = Image.open(path).convert("L")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def read_document(
    path: Path,
    prompt: str | None = None,
    schema: dict | None = None,
    with_image: bool = False,
    with_ocr: bool = True,
) -> OcrResult:
    """OCR `path`. With `prompt` and `schema`, also return the fields the model filled in.

    with_image also shows the model the page image; with_ocr=False skips Mistral OCR and
    sends the image alone (for marks the OCR engine skips, such as a handwritten cheque number).
    """
    path = Path(path)
    pdf = as_pdf(path)
    content: list[dict] = [{"type": "text", "text": prompt or "Reply with OK."}]
    if with_ocr:
        # A neutral filename: the model would otherwise read clues (like a cheque number) from it.
        content.append({"type": "file", "file": {
            "filename": "document.pdf",
            "file_data": "data:application/pdf;base64," + base64.b64encode(pdf).decode(),
        }})
    if with_image:
        # Placeholder for the cache key; the page is only rendered if the cache misses.
        content.append({"type": "image_url", "image_url": {"url": ""}})

    body: dict = {
        "model": MODEL,
        "provider": {"order": [PROVIDER], "allow_fallbacks": False},
        "messages": [{"role": "user", "content": content}],
        "temperature": 0,
        "seed": 0,
        "usage": {"include": True},
    }
    if with_ocr:
        body["plugins"] = [{"id": "file-parser", "pdf": {"engine": OCR_ENGINE}}]
    if schema is not None:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "fields", "strict": True, "schema": schema}}
    else:
        body["max_tokens"] = 50

    ledger.documents += 1
    cache_file = _cache_path(pdf, body)
    if cache_file and cache_file.exists():
        saved = json.loads(cache_file.read_text())
        ledger.cached += 1
        return OcrResult(saved["text"], saved["data"], Decimal(0), 0.0, cached=True)

    if with_image:
        png = base64.b64encode(page_image_png(path)).decode()
        content[-1]["image_url"]["url"] = "data:image/png;base64," + png
    result = _call(body, schema is not None)
    ledger.cost += result.cost
    if cache_file:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps({"text": result.text, "data": result.data, "cost": str(result.cost)}, indent=1))
    return result


def _cache_path(pdf: bytes, body: dict) -> Path | None:
    if os.environ.get("BOOKKEEPING_OCR_CACHE", "1") == "0":
        return None
    request = json.dumps({k: v for k, v in body.items() if k != "messages"}, sort_keys=True)
    texts = [part.get("text", "") for part in body["messages"][0]["content"] if part["type"] == "text"]
    with_image = any(part["type"] == "image_url" for part in body["messages"][0]["content"])
    digest = hashlib.sha256(
        f"{CACHE_VERSION}|{hashlib.sha256(pdf).hexdigest()}|{request}|{texts}|{with_image}".encode()
    ).hexdigest()
    return CACHE_DIR / f"{digest[:32]}.json"


def _call(body: dict, want_json: bool) -> OcrResult:
    headers = {"Authorization": f"Bearer {api_key()}"}
    problem = ""
    for attempt in range(1, ATTEMPTS + 1):
        started = time.monotonic()
        try:
            response = httpx.post(API_URL, json=body, headers=headers, timeout=300)
        except httpx.HTTPError as exc:
            problem = f"could not reach OpenRouter ({type(exc).__name__})"
        else:
            if response.status_code == 200:
                answer = response.json()
                message = answer["choices"][0]["message"]
                text = _ocr_text(message)
                cost = Decimal(str(answer.get("usage", {}).get("cost") or 0))
                if not want_json:
                    return OcrResult(text, None, cost, time.monotonic() - started, cached=False)
                try:
                    data = json.loads(message.get("content") or "")
                    return OcrResult(text, data, cost, time.monotonic() - started, cached=False)
                except json.JSONDecodeError:
                    problem = "the model returned no usable answer"
            elif response.status_code in (401, 403):
                raise OcrUnavailableError("OpenRouter rejected the API key in OPENROUTER_API_KEY.")
            elif response.status_code == 402:
                raise OcrUnavailableError("The OpenRouter account is out of credits.")
            else:
                problem = f"OpenRouter returned HTTP {response.status_code}"
        if attempt < ATTEMPTS:
            time.sleep(2 * attempt)
    raise OcrUnavailableError(f"OCR failed after {ATTEMPTS} attempts: {problem}.")


def _ocr_text(message: dict) -> str:
    parts = []
    for annotation in message.get("annotations") or []:
        for part in annotation.get("file", {}).get("content", []):
            if part.get("type") == "text":
                parts.append(part["text"])
    text = "\n".join(parts)
    # The plugin wraps the text in <file name="..."> ... </file>.
    lines = [line for line in text.splitlines() if not line.startswith(("<file", "</file"))]
    return "\n".join(lines).strip()
