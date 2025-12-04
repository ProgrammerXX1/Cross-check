# app/routers/check_pair.py
from __future__ import annotations

from typing import Dict, List

from fastapi import APIRouter, HTTPException, UploadFile, File, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from ..services.helpers.file_extract import (
    extract_text_from_file_bytes,
    norm_for_local,
)
from ..services.native_plagio import score_pair_native

router = APIRouter(prefix="/api/check", tags=["Originality – Pair"])


# ───────────────────────────────────────────────────────────────
# 1) Парная проверка по сырым текстам (всё C++)
# ───────────────────────────────────────────────────────────────

class PairCheckReq(BaseModel):
    text_a: str
    text_b: str


class PairCheckResp(BaseModel):
    score: float
    j: float

    c: float
    c_ab: float
    c_ba: float

    inter: int
    q_shingles: int
    d_shingles: int

    spans: List[Dict[str, int]]  # пустой список, C++ не отдаёт спаны


def _pair_resp_from_metrics(metrics: Dict[str, float]) -> PairCheckResp:
    return PairCheckResp(
        score=float(metrics["score"]),
        j=float(metrics["j"]),
        c=float(metrics["c"]),
        c_ab=float(metrics["c_ab"]),
        c_ba=float(metrics["c_ba"]),
        inter=int(metrics["inter"]),
        q_shingles=int(metrics["q_shingles"]),
        d_shingles=int(metrics["d_shingles"]),
        spans=[],  # всегда пусто
    )


@router.post("/pair", response_model=PairCheckResp)
def pair_check(payload: PairCheckReq):
    """
    Парная проверка: text_a vs text_b (k=9), всё через C++ score_pair_native.
    """
    text_a_norm = norm_for_local(payload.text_a)
    text_b_norm = norm_for_local(payload.text_b)

    if not text_a_norm.strip() or not text_b_norm.strip():
        raise HTTPException(400, "empty text_a or text_b after normalization")

    metrics = score_pair_native(text_a_norm, text_b_norm)
    return _pair_resp_from_metrics(metrics)


# ───────────────────────────────────────────────────────────────
# 2) Парная проверка по файлам (всё C++)
# ───────────────────────────────────────────────────────────────

class PairFilesResp(PairCheckResp):
    filename_a: str
    filename_b: str


@router.post("/pair_files", response_model=PairFilesResp)
async def pair_check_files(
    file_a: UploadFile = File(..., description="Первый файл (PDF/DOCX/TXT)"),
    file_b: UploadFile = File(..., description="Второй файл (PDF/DOCX/TXT)"),
    ocr: bool = Query(True, description="Включить OCR для PDF"),
    ocr_mode: str = Query(
        "speed",
        pattern="^(speed|balanced|quality)$",
        description="OCR режим: speed / balanced / quality",
    ),
    save_docx: bool = Query(
        False,
        description="Сохранять ли промежуточный DOCX в UPLOAD_DIR (как в /upload)",
    ),
):
    """
    Парная проверка по двум файлам (PDF/DOCX/TXT), всё через C++.
    A = file_a, B = file_b.
    """
    raw_a = await file_a.read()
    raw_b = await file_b.read()

    # извлечение текста в threadpool
    text_a, title_a = await run_in_threadpool(
        extract_text_from_file_bytes,
        raw_a,
        file_a.filename or "",
        save_docx,
        ocr,
        ocr_mode,
        "pair",
    )

    text_b, title_b = await run_in_threadpool(
        extract_text_from_file_bytes,
        raw_b,
        file_b.filename or "",
        save_docx,
        ocr,
        ocr_mode,
        "pair",
    )

    text_a_norm = norm_for_local(text_a)
    text_b_norm = norm_for_local(text_b)

    if not text_a_norm.strip() or not text_b_norm.strip():
        raise HTTPException(400, "empty text_a or text_b after normalization")

    metrics = score_pair_native(text_a_norm, text_b_norm)
    base = _pair_resp_from_metrics(metrics)

    return PairFilesResp(
        **base.dict(),
        filename_a=title_a or (file_a.filename or ""),
        filename_b=title_b or (file_b.filename or ""),
    )
