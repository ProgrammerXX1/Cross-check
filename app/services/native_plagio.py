# app/services/native_plagio.py
from __future__ import annotations

import ctypes
import threading
from dataclasses import dataclass
from typing import Dict, Any

from ..core.logger import logger


# Путь к библиотеке — она лежит в /usr/local/lib/libplagio.so
_LIB_PATH = "libplagio.so"


class PlagioScoreResult(ctypes.Structure):
    _fields_ = [
        ("score", ctypes.c_double),
        ("j", ctypes.c_double),
        ("c", ctypes.c_double),
        ("c_ab", ctypes.c_double),
        ("c_ba", ctypes.c_double),
        ("inter", ctypes.c_int32),
        ("q_shingles", ctypes.c_int32),
        ("d_shingles", ctypes.c_int32),
    ]


_lib = None
_score_fn = None
_load_lock = threading.Lock()


def _load_lib() -> None:
    global _lib, _score_fn
    if _lib is not None:
        return
    try:
        _lib = ctypes.CDLL(_LIB_PATH)
    except OSError as e:
        logger.error("Failed to load %s: %s", _LIB_PATH, e)
        raise

    _lib.score_pair_k9.restype = ctypes.c_int
    _lib.score_pair_k9.argtypes = [
        ctypes.c_char_p,              # text_a
        ctypes.c_char_p,              # text_b
        ctypes.POINTER(PlagioScoreResult),
    ]
    _score_fn = _lib.score_pair_k9
    logger.info("Loaded native plagiarism lib: %s", _LIB_PATH)


def score_pair_native(text_a: str, text_b: str) -> Dict[str, Any]:
    """
    Обёртка над C++ score_pair_k9.
    Возвращает словарь с теми же ключами, что и Python score_pair (без spans).
    """
    global _score_fn
    if _score_fn is None:
        # двукратная проверка под локом, чтобы не гонять _load_lib параллельно
        with _load_lock:
            if _score_fn is None:
                _load_lib()

    a_bytes = text_a.encode("utf-8", "ignore")
    b_bytes = text_b.encode("utf-8", "ignore")

    res = PlagioScoreResult()
    rc = _score_fn(a_bytes, b_bytes, ctypes.byref(res))
    if rc != 0:
        raise RuntimeError(f"score_pair_k9 failed with rc={rc}")

    return {
        "score": float(res.score),
        "j": float(res.j),
        "c": float(res.c),
        "c_ab": float(res.c_ab),
        "c_ba": float(res.c_ba),
        "inter": int(res.inter),
        "q_shingles": int(res.q_shingles),
        "d_shingles": int(res.d_shingles),
        # spans нет — это fast-ветка
        "spans": [],
    }
