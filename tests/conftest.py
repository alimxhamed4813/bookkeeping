import os
import sys
import pathlib

import pytest
from dotenv import find_dotenv, load_dotenv

sys.path.insert(0, str(pathlib.Path(__file__).parent))

load_dotenv(find_dotenv(usecwd=True))
HAS_OCR = bool(os.environ.get("OPENROUTER_API_KEY")) or any(pathlib.Path(".cache/ocr").glob("*.json"))
needs_ocr = pytest.mark.skipif(not HAS_OCR, reason="OCR needs OPENROUTER_API_KEY (or a filled .cache/ocr)")
