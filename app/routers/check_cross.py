# app/routers/check_cross.py
from __future__ import annotations

import time
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException, UploadFile, File, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from ..core.logger import logger
from ..services.helpers.file_extract import (
    extract_text_from_file_bytes,
    norm_for_local,
)
from ..services.native_plagio import score_pair_native

from concurrent.futures import ThreadPoolExecutor

router = APIRouter(prefix="/api/check/cross", tags=["Originality – Cross"])


# ───────────────────────────────────────────────────────────────
# Настройки для in-memory сессий
# ───────────────────────────────────────────────────────────────

# TTL сессии в секундах (по умолчанию 6 часов)
CROSS_SESSION_TTL_SEC = 6 * 60 * 60

# Жёсткий лимит на количество сессий и документов в одной сессии
CROSS_MAX_SESSIONS = 100
CROSS_MAX_DOCS_PER_SESSION = 200

# Максимум потоков для C++-обсчёта в одной сессии
NATIVE_MAX_WORKERS = 8

_sessions_lock = threading.Lock()


@dataclass
class CrossSessionDoc:
    idx: int
    # НОРМАЛИЗОВАННЫЙ текст (norm_for_local), с которым работаем в C++
    text: str
    filename: Optional[str]


@dataclass
class CrossSession:
    docs: List[CrossSessionDoc]
    created_at: float
    last_access: float


_CROSS_SESSIONS: Dict[str, CrossSession] = {}


def _cleanup_expired_sessions(now: Optional[float] = None) -> None:
    """
    Удаляет протухшие сессии по TTL.
    ВАЖНО: вызывать только под _sessions_lock.
    """
    if now is None:
        now = time.time()
    expired: List[str] = []
    for sid, sess in _CROSS_SESSIONS.items():
        if now - sess.last_access > CROSS_SESSION_TTL_SEC:
            expired.append(sid)

    for sid in expired:
        sess = _CROSS_SESSIONS.pop(sid, None)
        if sess is not None:
            logger.info(
                "[cross_sessions] cleanup: removed session_id=%s docs=%d",
                sid,
                len(sess.docs),
            )


def _get_or_create_session(session_id: str) -> CrossSession:
    """
    Получить сессию либо создать новую (если её не было).
    ВАЖНО: вызывать только под _sessions_lock.
    """
    now = time.time()
    _cleanup_expired_sessions(now)

    sess = _CROSS_SESSIONS.get(session_id)
    if sess is None:
        if len(_CROSS_SESSIONS) >= CROSS_MAX_SESSIONS:
            oldest_sid = min(
                _CROSS_SESSIONS.items(),
                key=lambda kv: kv[1].last_access,
            )[0]
            old = _CROSS_SESSIONS.pop(oldest_sid)
            logger.info(
                "[cross_sessions] evict oldest session_id=%s docs=%d",
                oldest_sid,
                len(old.docs),
            )

        now = time.time()
        sess = CrossSession(docs=[], created_at=now, last_access=now)
        _CROSS_SESSIONS[session_id] = sess
        logger.info("[cross_sessions] created session_id=%s", session_id)
    else:
        sess.last_access = time.time()

    return sess


# ───────────────────────────────────────────────────────────────
# Модели для батч-режима (stateless)
# ───────────────────────────────────────────────────────────────

class CrossBatchDocInfo(BaseModel):
    idx: int
    filename: str


class CrossBatchPairOut(BaseModel):
    # пара документов (i > j)
    i: int  # индекс "текущего" документа (например, студента i)
    j: int  # индекс документа, с которым сравниваем (j < i)

    score: float   # итоговый скор (jaccard)
    jaccard: float

    c_ab: float
    c_ba: float

    inter: int
    q_shingles: int
    d_shingles: int

    # spans сейчас не считаем (всё на C++)
    spans: List[Dict[str, int]]


class CrossBatchResp(BaseModel):
    docs: List[CrossBatchDocInfo]
    pairs: List[CrossBatchPairOut]


class CrossBatchTextReq(BaseModel):
    texts: List[str] = Field(
        default=["пример текста 1", "пример текста 2"],
        example=["пример текста 1", "пример текста 2"],
        description="Список текстов студентов",
    )


# ───────────────────────────────────────────────────────────────
# 1) Батч-кросс-проверка по ФАЙЛАМ (тр-угольная матрица i > j)
# ───────────────────────────────────────────────────────────────

@router.post("/batch_files", response_model=CrossBatchResp)
async def cross_batch_files(
    files: List[UploadFile] = File(
        ...,
        description="Набор работ студентов (PDF/DOCX/TXT)",
    ),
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
    max_docs: int = Query(
        50,
        ge=2,
        le=200,
        description="Максимальное число документов в батче (защита от OOM)",
    ),
):
    """
    Групповая кросс-проверка работ студентов по файлам (stateless, всё на C++).
    Для N файлов считаем пары (i, j) только для i > j.
    """
    if not files:
        raise HTTPException(400, "files is empty")

    if len(files) > max_docs:
        raise HTTPException(
            400,
            f"too many files: {len(files)} (max_docs={max_docs})",
        )

    filenames: List[str] = []
    texts_norm: List[str] = []

    # 1) извлекаем текст и нормализуем
    for f in files:
        raw = await f.read()
        text, title = await run_in_threadpool(
            extract_text_from_file_bytes,
            raw,
            f.filename or "",
            save_docx,
            ocr,
            ocr_mode,
            "cross_batch",
        )

        norm = norm_for_local(text)
        if not norm.strip():
            raise HTTPException(
                400,
                f"empty text after normalization for file: {f.filename or 'unknown'}",
            )

        filenames.append(title or (f.filename or ""))
        texts_norm.append(norm)

    n = len(texts_norm)
    logger.info("[cross_batch_files] docs=%d", n)

    docs_meta: List[CrossBatchDocInfo] = [
        CrossBatchDocInfo(idx=i, filename=filenames[i]) for i in range(n)
    ]

    pairs: List[CrossBatchPairOut] = []

    # 2) треугольная матрица: i > j, всё на C++
    for i in range(n):
        qi = texts_norm[i]
        for j in range(i):
            dj = texts_norm[j]

            metrics = score_pair_native(qi, dj)

            pairs.append(
                CrossBatchPairOut(
                    i=i,
                    j=j,
                    score=float(metrics["score"]),
                    jaccard=float(metrics["j"]),
                    c_ab=float(metrics["c_ab"]),
                    c_ba=float(metrics["c_ba"]),
                    inter=int(metrics["inter"]),
                    q_shingles=int(metrics["q_shingles"]),
                    d_shingles=int(metrics["d_shingles"]),
                    spans=[],  # C++ сейчас спаны не даёт
                )
            )

    pairs.sort(key=lambda p: p.score, reverse=True)

    return CrossBatchResp(
        docs=docs_meta,
        pairs=pairs,
    )


# ───────────────────────────────────────────────────────────────
# 2) Батч-кросс-проверка по ТЕКСТАМ (i > j, всё C++)
# ───────────────────────────────────────────────────────────────

@router.post("/batch_texts", response_model=CrossBatchResp)
def cross_batch_texts(
    payload: CrossBatchTextReq,
    max_docs: int = Query(
        50,
        ge=2,
        le=200,
        description="Максимальное число текстов в батче (защита от OOM)",
    ),
):
    """
    Групповая кросс-проверка по сырым текстам (stateless, всё C++).
    N текстов → пары (i, j) только для i > j.
    """
    texts = payload.texts or []
    if not texts:
        raise HTTPException(400, "texts is empty")

    if len(texts) > max_docs:
        raise HTTPException(
            400,
            f"too many texts: {len(texts)} (max_docs={max_docs})",
        )

    filenames: List[str] = []
    texts_norm: List[str] = []

    for idx, t in enumerate(texts):
        norm = norm_for_local(t or "")
        if not norm.strip():
            raise HTTPException(
                400,
                f"empty text after normalization at index={idx}",
            )

        texts_norm.append(norm)
        filenames.append(f"text_{idx + 1}")

    n = len(texts_norm)
    logger.info("[cross_batch_texts] docs=%d", n)

    docs_meta: List[CrossBatchDocInfo] = [
        CrossBatchDocInfo(idx=i, filename=filenames[i]) for i in range(n)
    ]

    pairs: List[CrossBatchPairOut] = []

    for i in range(n):
        qi = texts_norm[i]
        for j in range(i):
            dj = texts_norm[j]

            metrics = score_pair_native(qi, dj)

            pairs.append(
                CrossBatchPairOut(
                    i=i,
                    j=j,
                    score=float(metrics["score"]),
                    jaccard=float(metrics["j"]),
                    c_ab=float(metrics["c_ab"]),
                    c_ba=float(metrics["c_ba"]),
                    inter=int(metrics["inter"]),
                    q_shingles=int(metrics["q_shingles"]),
                    d_shingles=int(metrics["d_shingles"]),
                    spans=[],
                )
            )

    pairs.sort(key=lambda p: p.score, reverse=True)

    return CrossBatchResp(
        docs=docs_meta,
        pairs=pairs,
    )


# ───────────────────────────────────────────────────────────────
# 3) ONLINE-режим: сессии в памяти (тексты, C++-ядро)
# ───────────────────────────────────────────────────────────────

class CrossDocHitOut(BaseModel):
    idx: int  # индекс документа в сессии

    score: float
    j: float

    c: float
    c_ab: float
    c_ba: float

    inter: int
    q_shingles: int
    d_shingles: int

    spans: List[Dict[str, int]]  # пустой список, C++ спаны не считает


class SessionCheckTextReq(BaseModel):
    session_id: str
    text: str
    filename: Optional[str] = None
    save_to_session: bool = True


class SessionCheckTextResp(BaseModel):
    session_id: str
    new_doc_idx: Optional[int]
    hits: List[CrossDocHitOut]


def _compute_hits_native(norm: str, docs_snapshot: List[CrossSessionDoc]) -> List[CrossDocHitOut]:
    """
    Параллельный обсчёт score_pair_native по всем документам сессии.
    """
    if not docs_snapshot:
        return []

    def one(d: CrossSessionDoc) -> CrossDocHitOut:
        metrics = score_pair_native(norm, d.text)
        return CrossDocHitOut(
            idx=d.idx,
            score=float(metrics["score"]),
            j=float(metrics["j"]),
            c=float(metrics["c"]),
            c_ab=float(metrics["c_ab"]),
            c_ba=float(metrics["c_ba"]),
            inter=int(metrics["inter"]),
            q_shingles=int(metrics["q_shingles"]),
            d_shingles=int(metrics["d_shingles"]),
            spans=[],
        )

    workers = min(NATIVE_MAX_WORKERS, max(1, len(docs_snapshot)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        hits = list(ex.map(one, docs_snapshot))

    hits.sort(key=lambda h: h.score, reverse=True)
    return hits


@router.post("/session/check_text", response_model=SessionCheckTextResp)
def session_check_text(payload: SessionCheckTextReq):
    """
    ONLINE-режим по тексту (кросс-проверка внутри сессии, всё C++).
    """
    sid = payload.session_id.strip()
    if not sid:
        raise HTTPException(400, "session_id is empty")

    norm = norm_for_local(payload.text or "")
    if not norm.strip():
        raise HTTPException(400, "empty text after normalization")

    # 1) snapshot сессии под коротким lock
    with _sessions_lock:
        sess = _get_or_create_session(sid)
        if len(sess.docs) >= CROSS_MAX_DOCS_PER_SESSION and payload.save_to_session:
            raise HTTPException(
                400,
                f"session docs limit reached: {CROSS_MAX_DOCS_PER_SESSION}",
            )
        docs_snapshot = list(sess.docs)

    # 2) обсчёт в C++ вне lock, параллельно
    hits = _compute_hits_native(norm, docs_snapshot)

    # 3) при необходимости добавляем новый документ в сессию
    new_idx: Optional[int] = None
    if payload.save_to_session:
        with _sessions_lock:
            sess = _get_or_create_session(sid)
            if len(sess.docs) >= CROSS_MAX_DOCS_PER_SESSION:
                raise HTTPException(
                    400,
                    f"session docs limit reached: {CROSS_MAX_DOCS_PER_SESSION}",
                )

            new_idx = max((d.idx for d in sess.docs), default=-1) + 1
            sess.docs.append(
                CrossSessionDoc(
                    idx=new_idx,
                    text=norm,
                    filename=payload.filename,
                )
            )
            logger.info(
                "[cross_session] session_id=%s added idx=%d docs_now=%d",
                sid,
                new_idx,
                len(sess.docs),
            )

    return SessionCheckTextResp(
        session_id=sid,
        new_doc_idx=new_idx,
        hits=hits,
    )


# ───────────────────────────────────────────────────────────────
# 4) ONLINE-режим: сессии в памяти (файлы, C++-ядро)
# ───────────────────────────────────────────────────────────────

class SessionCheckFileResp(BaseModel):
    session_id: str
    filename: str
    new_doc_idx: Optional[int]
    hits: List[CrossDocHitOut]


@router.post("/session/check_file", response_model=SessionCheckFileResp)
async def session_check_file(
    session_id: str = Query(..., description="ID сессии перекрёстной проверки"),
    file: UploadFile = File(..., description="Файл студента (PDF/DOCX/TXT)"),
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
    save_to_session: bool = Query(
        True,
        description="Добавлять ли этот файл в сессию после проверки",
    ),
):
    """
    ONLINE-режим по файлу (DOCX/PDF/TXT, всё C++).
    """
    sid = session_id.strip()
    if not sid:
        raise HTTPException(400, "session_id is empty")

    # 1) извлекаем текст из файла
    raw = await file.read()
    text, title = await run_in_threadpool(
        extract_text_from_file_bytes,
        raw,
        file.filename or "",
        save_docx=save_docx,
        ocr=ocr,
        ocr_mode=ocr_mode,
        log_prefix="cross_session",
    )

    norm = norm_for_local(text)
    if not norm.strip():
        raise HTTPException(400, "empty text after normalization")

    # 2) snapshot сессии
    with _sessions_lock:
        sess = _get_or_create_session(sid)
        if len(sess.docs) >= CROSS_MAX_DOCS_PER_SESSION and save_to_session:
            raise HTTPException(
                400,
                f"session docs limit reached: {CROSS_MAX_DOCS_PER_SESSION}",
            )
        docs_snapshot = list(sess.docs)

    # 3) обсчёт в C++ вне lock, параллельно
    hits = _compute_hits_native(norm, docs_snapshot)

    filename_final = title or (file.filename or "")

    # 4) опционально сохраняем документ в сессию
    new_idx: Optional[int] = None
    if save_to_session:
        with _sessions_lock:
            sess = _get_or_create_session(sid)
            if len(sess.docs) >= CROSS_MAX_DOCS_PER_SESSION:
                raise HTTPException(
                    400,
                    f"session docs limit reached: {CROSS_MAX_DOCS_PER_SESSION}",
                )

            new_idx = max((d.idx for d in sess.docs), default=-1) + 1
            sess.docs.append(
                CrossSessionDoc(
                    idx=new_idx,
                    text=norm,
                    filename=filename_final,
                )
            )
            logger.info(
                "[cross_session] session_id=%s added idx=%d docs_now=%d",
                sid,
                new_idx,
                len(sess.docs),
            )

    return SessionCheckFileResp(
        session_id=sid,
        filename=filename_final,
        new_doc_idx=new_idx,
        hits=hits,
    )


# ───────────────────────────────────────────────────────────────
# 5) Вспомогательные эндпоинты для мониторинга сессий
# ───────────────────────────────────────────────────────────────

class CrossSessionShort(BaseModel):
    session_id: str
    docs_count: int
    created_at: float
    last_access: float


@router.get("/sessions", response_model=List[CrossSessionShort])
def list_cross_sessions():
    now = time.time()
    with _sessions_lock:
        _cleanup_expired_sessions(now)
        return [
            CrossSessionShort(
                session_id=sid,
                docs_count=len(sess.docs),
                created_at=sess.created_at,
                last_access=sess.last_access,
            )
            for sid, sess in _CROSS_SESSIONS.items()
        ]


@router.delete("/sessions/{session_id}")
def delete_cross_session(session_id: str):
    with _sessions_lock:
        sess = _CROSS_SESSIONS.pop(session_id, None)
        if sess is None:
            raise HTTPException(404, f"session_id={session_id} not found")
        logger.info(
            "[cross_sessions] manual delete session_id=%s docs=%d",
            session_id,
            len(sess.docs),
        )
        return {"session_id": session_id, "deleted_docs": len(sess.docs)}
