"""검색어와 분류값을 토큰화하고 키워드 점수를 계산한다."""

from __future__ import annotations

import math
import re
from typing import Any

from app.services.language import agegroup, timeref
from app.services.retrieval import search, synonyms
from app.services.table_binding import band


def norm(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", value or "")


TARGET_PARTS = re.compile(r"[,·/()]|\s및\s")


def mentioned_whole(names: list[str], said: str) -> list[str]:
    """이름 그대로 말한 대상 (더 긴 이름의 일부로만 걸린 것은 뺀다)"""
    whole = [t for t in names if norm(t) in said]
    return [t for t in whole if not any(norm(t) in norm(o) and t != o for o in whole)]


def mentioned_targets(targets: list[str], said: str) -> list[str]:
    names = [t for t in dict.fromkeys(targets) if t and t != "전체"]
    if whole := mentioned_whole(names, said):
        return whole

    def parts(t: str) -> list[str]:
        return [p for p in (norm(x) for x in TARGET_PARTS.split(t)) if len(p) >= 2]

    return [t for t in names if any(p in said for p in parts(t))]


WORD_SPLIT = re.compile(r"[_\s/·,()\[\]–\-]+")


TOTAL_WORDS = {"계", "합계", "전체", "소계"}


def stem(word: str) -> str:
    w = norm(word)
    return w[:-1] if len(w) > 2 and w.endswith("수") else w


def word_set(names: list[str]) -> set[str]:
    out = set()
    for name in names:
        for part in WORD_SPLIT.split(name or ""):
            if (w := stem(part)) and w not in TOTAL_WORDS:
                out.add(w)
    return out


RANK_VALUES_MAX = 30


def rank_values(c: dict[str, Any]) -> list[str]:
    values = c.get("values") or []
    if values and len(values) <= RANK_VALUES_MAX:
        return values
    return c.get("sample_values") or []


VALUE_PARTS = re.compile(r"[^0-9A-Za-z가-힣\s]+")


def value_keys(value: str) -> set[str]:
    keys = {norm(value)} | {norm(part) for part in VALUE_PARTS.split(value)}
    keys.discard("")
    return keys


AGE_AXIS = re.compile(r"연령|나이|각세|\d+세")


AGE_INDEX = re.compile(r"노령화지수|부양비|중위연령|평균연령")


def has_age_axis(t: dict[str, Any]) -> bool:
    return (
        any(AGE_AXIS.search(n) for n in t["class_n"])
        or len(set(re.findall(r"\d+세", t["meta_n"]))) >= 3
        or bool(AGE_INDEX.search(t["meta_n"]))
    )


def has_value(t: dict[str, Any], key: str) -> bool:
    return key in t["meta_n"] or key in t.get("values_n", ())


def _child_count_values(t: dict[str, Any]) -> set[tuple[int, int | None]]:
    counts = {
        count
        for item in t.get("items") or []
        for count in agegroup.child_counts(item["name"], child_axis="자녀수" in t["name_n"])
    }
    for c in t.get("classifications") or []:
        child_axis = bool(agegroup.CHILD_COUNT_AXES.search(c["name"]))
        for label in c.get("values") or c.get("sample_values") or []:
            counts.update(agegroup.child_counts(label, child_axis=child_axis))
    return counts


def keyword_query(slots: dict[str, Any]) -> str:
    question = slots.get("question") or slots["topic"]
    question = timeref.RECENT_N_YEARS.sub(" ", question)
    # 정의어('고령산모' = 모의 연령 35세 이상)는 한 낱말이고 그 축으로 나뉜 표에서 찾는다:
    # 안의 말('고령')을 동의어로 펼치지 않고 축 이름을 더한다 (그러지 않으면 고령인구 표가 앞선다)
    defined = [w.word for w in band.asked_words([question])]
    text = synonyms.keyword_text(question, exclude=slots.get("exclude") or None, whole=defined)
    return " ".join([text, *band.defined_axes([question])])


def query_tokens(slots: dict[str, Any], text: str | None = None) -> list[dict[str, Any]]:
    words = re.findall(r"[0-9A-Za-z가-힣]+", keyword_query(slots) if text is None else text)
    values = norm(" ".join(slots["conditions"]["items"]))
    excluded = {v for w in slots.get("exclude") or [] for v in variants(w)}
    tokens = []
    for w in dict.fromkeys(words):
        if w in search.STOPWORDS or excluded & set(variants(w)):
            continue
        tokens.append({"variants": variants(w), "value": bool(values) and w in values})
    return tokens


def variants(word: str) -> list[str]:
    if len(word) >= 3 and word.endswith(search.SUFFIXES):
        return [word, word[:-1]]
    return [word]


def _found(variants: list[str], field: str) -> bool:
    return any(v in field for v in variants)


def contrast_words(tables: list[dict[str, Any]], slots: dict[str, Any]) -> set[str]:
    idx = search.value_index(tables)
    words = re.findall(r"[0-9A-Za-z가-힣]+", slots.get("question") or "")
    out = set()
    for w in slots.get("exclude") or []:
        keys = set().union(*(idx.get(v, set()) for v in variants(w)))
        if not keys or not search.value_like(tables, w):
            continue
        for o in words:
            if o == w or set(variants(o)) & set(variants(w)) or len(o) < 2:
                continue
            if any(keys & idx.get(v, set()) for v in variants(o)):
                out.add(w)
                break
    return out


def _in_any(tables: list[dict[str, Any]], vs: list[str]) -> bool:
    return any(
        _found(vs, t["name_n"]) or _found(vs, t["path_n"]) or _found(vs, t["meta_n"])
        for t in tables
    )


def split_compounds(
    tables: list[dict[str, Any]], tokens: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    idx = search.value_index(tables)
    have = {v for t in tokens for v in t["variants"]}
    out = list(tokens)
    for token in tokens:
        word = token["variants"][0]
        if len(word) < 4:
            continue
        for cut in range(len(word) - 2, 1, -1):
            head, rest = word[:cut], word[cut:]
            if norm(head) in idx and _in_any(tables, variants(rest)):
                if head not in have:
                    out.append({"variants": [head], "value": True})
                    have.add(head)
                break
    return out


def keyword_scores(tables: list[dict[str, Any]], tokens: list[dict[str, Any]]) -> list[float]:
    tokens = split_compounds(tables, tokens)
    n = len(tables)
    idf = []
    for token in tokens:
        variants = token["variants"]
        df = sum(
            _found(variants, t["name_n"])
            or _found(variants, t["path_n"])
            or _found(variants, t["meta_n"])
            for t in tables
        )
        idf.append(math.log((n + 1) / (df + 1)) if df else math.log(n + 1))
    total = sum(idf)
    if total == 0:
        return [0.0] * n
    scores = []
    for t in tables:
        s = 0.0
        for token, w in zip(tokens, idf, strict=True):
            s += w * max(
                (
                    1.0 if token["value"] else search.FIELD_WEIGHTS[f]
                    for f in ("name", "path", "meta")
                    if _found(token["variants"], t[f"{f}_n"])
                ),
                default=0.0,
            )
        scores.append(s / total)
    return scores
