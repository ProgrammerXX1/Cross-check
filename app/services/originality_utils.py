from __future__ import annotations

from dataclasses import dataclass
from typing import List, Dict, Any, Tuple, Set

from ..services.helpers.normalizer import normalize_for_shingles, simple_tokens
# если файл лежит в app/services/originality_utils.py, то будет:
# from .helpers.normalizer import normalize_for_shingles, simple_tokens


# ───────────────────────────────────────────────────────────────
# Настройки шинглов
# ───────────────────────────────────────────────────────────────

# Только один размер шингла по словам
WORD_KS: Tuple[int, ...] = (9,)

# Символьные шинглы сейчас не используем, поле оставлено для совместимости
CHAR_KS: Tuple[int, ...] = ()


# ───────────────────────────────────────────────────────────────
# Вспомогательные функции по шинглам и позициям
# ───────────────────────────────────────────────────────────────

def _word_shingles(tokens: List[str], k: int) -> Set[int]:
    """
    Простейшие шинглы по словам:
      shingle = ' '.join(tokens[i : i+k])
      hash(shingle) → int
    """
    n = len(tokens)
    if n < k:
        return set()

    res: Set[int] = set()
    for i in range(n - k + 1):
        sh = " ".join(tokens[i : i + k])
        res.add(hash(sh))
    return res


def _token_char_positions(tokens: List[str]) -> List[int]:
    """
    Стартовая позиция каждого токена в строке вида "t0 t1 t2 ...".

    Пример:
      tokens = ["abc", "de", "f"]
      строка = "abc de f"
      позиции: [0, 4, 7]
    """
    starts: List[int] = []
    pos = 0
    for i, t in enumerate(tokens):
        starts.append(pos)
        pos += len(t)
        if i + 1 < len(tokens):
            pos += 1  # пробел между токенами
    return starts


def _word_shingle_pos_map(tokens: List[str], k: int) -> Dict[int, List[int]]:
    """
    hash(shingle) -> список стартовых индексов по токенам.

    Нужен, чтобы по хэшу шингла знать, где он встречается (в каких позициях).
    """
    n = len(tokens)
    out: Dict[int, List[int]] = {}
    if n < k:
        return out

    for i in range(n - k + 1):
        sh = " ".join(tokens[i : i + k])
        h = hash(sh)
        out.setdefault(h, []).append(i)
    return out


# ───────────────────────────────────────────────────────────────
# MiniDoc
# ───────────────────────────────────────────────────────────────

@dataclass
class MiniDoc:
    # Нормализованный текст (normalize_for_shingles)
    text: str
    # Токены после нормализации
    tokens: List[str]
    # k -> множество шинглов по словам
    word_shingles: Dict[int, Set[int]]
    # k -> множество шинглов по символам (оставлено для совместимости)
    char_shingles: Dict[int, Set[int]]


def make_mini_doc(text: str) -> MiniDoc:
    """
    Строим MiniDoc для локальных проверок.

    ВАЖНО:
      Здесь снова вызывается normalize_for_shingles.
      Если до этого уже делали norm_for_local/normalize_for_shingles,
      то будет "двойная" нормализация — она безопасна.
    """
    norm = normalize_for_shingles(text or "")
    toks = simple_tokens(norm)

    word_sh: Dict[int, Set[int]] = {}
    for k in WORD_KS:
        word_sh[k] = _word_shingles(toks, k)

    # Символьные шинглы сейчас не считаем
    char_sh: Dict[int, Set[int]] = {}

    return MiniDoc(
        text=norm,
        tokens=toks,
        word_shingles=word_sh,
        char_shingles=char_sh,
    )


# ───────────────────────────────────────────────────────────────
# Метрики по множествам
# ───────────────────────────────────────────────────────────────

def _jc_from_sets(a: Set[int], b: Set[int]) -> Tuple[int, int, int, float, float]:
    """
    Базовые метрики по множествам шинглов.

    Возвращает:
      inter, q_size, d_size, jaccard, containment_q

    где:
      inter        = |A ∩ B|
      q_size       = |A|
      d_size       = |B|
      jaccard      = inter / (|A| + |B| − inter)
      containment_q= inter / |A|   (покрытие "query")
    """
    qn = len(a)
    dn = len(b)
    if qn == 0 or dn == 0:
        return 0, qn, dn, 0.0, 0.0

    inter = len(a & b)
    if inter == 0:
        return 0, qn, dn, 0.0, 0.0

    union = qn + dn - inter
    if union <= 0:
        union = 1

    j = inter / union
    c_q = inter / qn if qn > 0 else 0.0
    return inter, qn, dn, j, c_q


# ───────────────────────────────────────────────────────────────
# Основная функция score_pair
# ───────────────────────────────────────────────────────────────

def score_pair(query: MiniDoc, doc: MiniDoc) -> Dict[str, Any]:
    """
    Считаем метрики только по словесным шинглам k=9.

    Направленность:
      A = query  (первый текст),
      B = doc    (второй текст).

    Возвращаем словарь с ключами:
      score   – итоговый скор (равен Jaccard j)
      j       – Jaccard(A,B)
      c       – синоним c_ab (для совместимости)
      c_ab    – покрытие A текстом B  = inter / |A|
      c_ba    – покрытие B текстом A  = inter / |B|
      inter   – |A ∩ B|
      q_shingles – |A|
      d_shingles – |B|
      spans   – массив диапазонов совпадений:
                 [
                   {"offset_a": ..., "limit_a": ..., "offset_b": ..., "limit_b": ...},
                   ...
                 ]
                 offset/limit – индексы по символам в НОРМАЛИЗОВАННЫХ строках.
    """
    out: Dict[str, Any] = {}

    # ── 1. Базовые множества шинглов для k=9 ─────────────────────
    k = 9
    sq = query.word_shingles.get(k) or set()
    sd = doc.word_shingles.get(k) or set()
    inter, qn, dn, j, c_ab = _jc_from_sets(sq, sd)
    c_ba = inter / dn if dn > 0 else 0.0

    # Базовые метрики
    out["score"] = float(j)          # для k=9 score = j
    out["j"] = float(j)

    out["c"] = float(c_ab)           # старое имя = покрытие A текстом B
    out["c_ab"] = float(c_ab)
    out["c_ba"] = float(c_ba)

    out["inter"] = int(inter)
    out["q_shingles"] = int(qn)
    out["d_shingles"] = int(dn)

    # Если пересечений нет — спаны пустые
    if inter == 0:
        out["spans"] = []
        return out

    # ── 2. Позиции токенов в символах ────────────────────────────
    token_starts_a = _token_char_positions(query.tokens)
    token_starts_b = _token_char_positions(doc.tokens)

    # Карты: hash(shingle) -> список позиций по токенам
    pos_map_a = _word_shingle_pos_map(query.tokens, k)
    pos_map_b = _word_shingle_pos_map(doc.tokens, k)

    # Общие шинглы по хэшу
    common = set(pos_map_a.keys()) & set(pos_map_b.keys())
    if not common:
        out["spans"] = []
        return out

    # ── 3. Собираем ВСЕ интервалы по совпадающим шинглам ────────
    spans_a_set: Set[Tuple[int, int]] = set()
    spans_b_set: Set[Tuple[int, int]] = set()

    for h in common:
        # Для каждого общего шингла собираем все его позиции в A
        for ia in pos_map_a[h]:
            if 0 <= ia < len(token_starts_a):
                start_a = token_starts_a[ia]
                last_a = min(ia + k - 1, len(query.tokens) - 1)
                end_a = token_starts_a[last_a] + len(query.tokens[last_a])
                spans_a_set.add((start_a, end_a))

        # И все его позиции в B
        for ib in pos_map_b[h]:
            if 0 <= ib < len(token_starts_b):
                start_b = token_starts_b[ib]
                last_b = min(ib + k - 1, len(doc.tokens) - 1)
                end_b = token_starts_b[last_b] + len(doc.tokens[last_b])
                spans_b_set.add((start_b, end_b))

    # ── 4. Сортируем и склеиваем по индексам A↔B ─────────────────
    # Здесь простой подход: 1-й span A ↔ 1-й span B, и т.д.
    spans_a = sorted(spans_a_set, key=lambda x: x[0])
    spans_b = sorted(spans_b_set, key=lambda x: x[0])

    n = min(len(spans_a), len(spans_b))
    merged: List[Dict[str, int]] = []
    for i in range(n):
        a_start, a_end = spans_a[i]
        b_start, b_end = spans_b[i]
        merged.append(
            {
                "offset_a": int(a_start),
                "limit_a": int(a_end),
                "offset_b": int(b_start),
                "limit_b": int(b_end),
            }
        )

    out["spans"] = merged
    return out
