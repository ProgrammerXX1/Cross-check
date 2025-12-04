# app/services/converters/file_extract.py
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Tuple

from ...core.logger import logger
from ...core.memlog import log_mem
from ...core.config import UPLOAD_DIR
from ...core.runtime_cfg import get_runtime_cfg

from ..converters.pdf_heavy import extract_and_normalize_pdf
from ..converters.pdf_convert import smart_pdf_to_docx
from ..converters.docx_utils import extract_docx_text
from ..helpers.normalizer import simple_tokens, normalize_for_shingles


def bytes_to_text_utf8(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "ignore")


def guess_ext(fname: str) -> str:
    fname = (fname or "").lower()
    if fname.endswith((".txt", ".log", ".md")):
        return "txt"
    if fname.endswith(".docx"):
        return "docx"
    if fname.endswith(".pdf"):
        return "pdf"
    return ""


def norm_for_local(text: str) -> str:
    """
    Нормализация для локальных проверок (pair/cross).
    """
    return normalize_for_shingles(text or "")


def extract_text_from_file_bytes(
    raw: bytes,
    fname: str,
    *,
    save_docx: bool,
    ocr: bool,
    ocr_mode: str,
    log_prefix: str = "extract",
) -> Tuple[str, str]:
    """
    Унифицированное извлечение текста из PDF/DOCX/TXT для pair/cross-проверок.

    Важно:
      - НЕ пишет в corpus.jsonl
      - НЕ создаёт doc_id
    """
    rt_cfg = get_runtime_cfg()
    ocr_lang = rt_cfg.ocr.lang
    ocr_workers = rt_cfg.ocr.workers

    ctype_guess = guess_ext(fname)

    prefix = f"[{log_prefix}_extract] "

    logger.info(
        "%sstart fname=%s, ext=%s, bytes=%d, save_docx=%s, ocr=%s, ocr_mode=%s",
        prefix,
        fname,
        ctype_guess,
        len(raw),
        save_docx,
        ocr,
        ocr_mode,
    )
    log_mem(f"{log_prefix}_extract: start fname={fname}")

    # 1) извлечение текста
    if ctype_guess == "txt":
        text = bytes_to_text_utf8(raw)

    elif ctype_guess == "docx":
        try:
            text = extract_docx_text(raw)
        except RuntimeError as e:
            logger.error("%sdocx extract failed: %s", prefix, e)
            from fastapi import HTTPException
            raise HTTPException(500, str(e))

    elif ctype_guess == "pdf":
        from fastapi import HTTPException

        try:
            text = extract_and_normalize_pdf(
                raw,
                try_ocr=ocr,
                dpi=200,
                psm=3,
                return_debug=False,
                ocr_mode=ocr_mode,
                lang=ocr_lang,
                ocr_workers=ocr_workers,
            )
        except Exception as e:
            logger.error("%sPDF extract failed: %s", prefix, e)
            raise HTTPException(500, f"PDF extract failed: {e}")

        # опционально — сохранить DOCX версию, как в upload
        if save_docx:
            try:
                docx_bytes = smart_pdf_to_docx(
                    raw,
                    try_ocr=ocr,
                    ocr_mode=ocr_mode,
                    force_ocr=False,
                    lang=ocr_lang,
                    ocr_workers=ocr_workers,
                )
                UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
                base = hashlib.sha256(raw).hexdigest()[:12]
                out_path = UPLOAD_DIR / f"{base}.docx"
                out_path.write_bytes(docx_bytes)
            except Exception as e:
                logger.error(
                    "%sdocx conversion failed for %s: %s",
                    prefix,
                    fname,
                    e,
                )
    else:
        from fastapi import HTTPException

        logger.error("%sunsupported extension fname=%s", prefix, fname)
        raise HTTPException(400, f"unsupported file extension: {fname or 'unknown'}")

    if not text.strip():
        from fastapi import HTTPException

        logger.warning(
            "%sempty text after extraction fname=%s",
            prefix,
            fname,
        )
        raise HTTPException(400, "empty text after extraction")

    # заголовок — из имени файла
    base_name = Path(fname).name if fname else ""
    if "." in base_name:
        title = base_name.rsplit(".", 1)[0]
    else:
        title = base_name or ""

    toks = simple_tokens(text)
    logger.info(
        "%sdone fname=%s, title=%s, bytes=%d, tokens=%d",
        prefix,
        fname,
        title,
        len(raw),
        len(toks),
    )
    log_mem(f"{log_prefix}_extract: done fname={fname}")

    return text, title
