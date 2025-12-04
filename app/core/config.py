# app/core/config.py
import os
from pathlib import Path
from dotenv import load_dotenv

# Загружаем .env
load_dotenv()

# Корень рантайма
ROOT = Path(
    os.environ.get(
        "PLAGIO_ROOT",
        Path(__file__).resolve().parents[2] / "runtime",
    )
)

# Основные директории, реально используемые в коде
UPLOAD_DIR = ROOT / "uploads"
LOGS_DIR   = ROOT / "logs"

for p in (UPLOAD_DIR, LOGS_DIR):
    p.mkdir(parents=True, exist_ok=True)

# ── OCR дефолты ───────────────────────────────────────────────────────────────

OCR_LANG_DEFAULT = os.environ.get("PLAGIO_OCR_LANG", "kaz+rus+eng")
OCR_WORKERS_DEFAULT = int(os.environ.get("PLAGIO_OCR_WORKERS", "12"))
