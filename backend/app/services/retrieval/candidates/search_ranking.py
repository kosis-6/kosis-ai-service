from __future__ import annotations

import re
from typing import Any

from app.services import search_rules
from app.services.retrieval import search, synonyms, vector_search
from app.services.retrieval.candidates import search_support, search_terms
from app.services.statistics import indicators


async def dense_scores(question: str) -> list[float] | None:
    await search.load_tables()
    if search._vectors is None:
        return None
    query = await vector_search.embed_query(question)
    return None if query is None else vector_search.scores(search._vectors, query)


def mean_scores(a: list[float], b: list[float]) -> list[float]:
    """두 점수의 평균.

    그사이 목록에 표가 늘었으면 둘 다 점수가 있는 앞쪽 표까지.
    """
    return [(x + y) / 2 for x, y in zip(a, b, strict=False)]


DICT_TERM_MIN = 3


_dict_terms: dict[str, tuple[str, ...]] = {}


_dict_index: dict[str, str] = {}


def dict_terms(word: str) -> tuple[str, ...]:
    if word not in _dict_terms:
        if not _dict_index:
            _dict_index.update({search_terms.norm(k): v for k, v in synonyms.load().items()})
        own = search_terms.norm(word)
        extra = (_dict_index.get(own) or _dict_index.get(own.removesuffix("별")) or "").split()
        keys = {search_terms.norm(x).removesuffix("별") for x in extra}
        _dict_terms[word] = tuple(
            sorted(k for k in keys if len(k) >= DICT_TERM_MIN and k not in own)
        )
    return _dict_terms[word]


def by_dictionary(t: dict[str, Any], word: str) -> bool:
    return any(
        k in t["name_n"] or any(k in n for n in t["class_n"]) or search_terms.has_value(t, k)
        for k in dict_terms(word)
    )


def bigrams(value: str) -> set[str]:
    return {value[i : i + 2] for i in range(len(value) - 1)}


def name_similarity(query: str, name: str) -> float:
    a, b = bigrams(query), bigrams(name)
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


def relevance(keyword: float, name_sim: float, dense: float | None) -> float:
    lexical = keyword + search.NAME_WEIGHT * name_sim
    if dense is None:
        return lexical
    return dense + (search.KEYWORD_WEIGHT * lexical if keyword >= search.KEYWORD_GATE else 0.0)


def wants_current(slots: dict[str, Any]) -> bool:
    c = slots["conditions"]
    if (ref := slots.get("time_ref")) and ref.get("open_end") and c["year_end"] is None:
        return True
    return (
        c["year"] is None
        and c["year_end"] is None
        and not search.PAST.search(slots.get("question", ""))
    )


def recency_bonus(t: dict[str, Any], slots: dict[str, Any]) -> float:
    if not slots.get("projection") and search.PROJECTION_TABLE.search(
        t["survey_name"] + t["name_n"]
    ):
        return 0.0
    long_span = t["end_year"] - t["start_year"] >= search.LONG_SPAN_YEARS
    stale = not long_span and t["end_year"] <= search.STALE_END_YEAR
    return (
        search.RECENT_BONUS * (t["end_year"] >= search.RECENT_END_YEAR)
        + search.LONG_SPAN_BONUS * long_span
        - search.STALE_PENALTY * stale
    )


CYCLE_BONUS = 0.08


CYCLE_MONTH = re.compile(
    r"월별|월간|매달|매월|달마다|다달이|지난\s*달|이번\s*달|저번\s*달|전월"
    r"|(?<!\d)(?:1[0-2]|[1-9])\s*월(?!\s*\d{1,2}\s*일)(?!\s*(?:말|초)?\s*기준)"
)


CYCLE_QUARTER = re.compile(r"분기")


CYCLE_HALF = re.compile(r"[상하]반기|반기별")


TABLE_CYCLE = re.compile(r"(?:^|,\s*)(월|분기|반기)\s*\(")


def asked_cycle(question: str) -> str | None:
    if CYCLE_QUARTER.search(question):
        return "분기"
    if CYCLE_HALF.search(question):
        return "반기"
    if CYCLE_MONTH.search(question):
        return "월"
    return None


def cycle_bonus(t: dict[str, Any], want: str) -> float:
    have = set(TABLE_CYCLE.findall(t.get("period") or ""))
    if want == "월":
        return CYCLE_BONUS if "월" in have else 0.0
    if want == "분기":
        return CYCLE_BONUS if "분기" in have else (CYCLE_BONUS / 2 if "월" in have else 0.0)
    return CYCLE_BONUS if have else 0.0


def _population_unmentioned(t: dict[str, Any], said_n: str) -> bool:
    words = search.SURVEY_POPULATION.get(t["survey_name"])
    return bool(words) and not any(search_terms.norm(w) in said_n for w in words)


def unasked_modifiers(t: dict[str, Any], said: str) -> list[str]:
    return [
        m
        for m, asked in search.SUBSET_MODIFIERS.items()
        if m in t["name_n"] and not asked.search(said)
    ]


def rank(
    tables: list[dict[str, Any]], slots: dict[str, Any], dense: list[float] | None = None
) -> list[dict[str, Any]]:
    if slots.get("exclude"):
        contrast = search_terms.contrast_words(tables, slots)
        if contrast:
            slots = {**slots, "exclude": [w for w in slots["exclude"] if w not in contrast]}
    text = search_terms.keyword_query(slots)
    tokens = search_terms.query_tokens(slots, text)
    query = search_terms.norm(text)
    said = f"{slots.get('question', '')} {slots['topic']} {slots.get('target') or ''}"
    keywords = search_terms.keyword_scores(tables, tokens)
    if dense is not None:
        top = max(keywords, default=0.0) or 1.0
        keywords = [k / top for k in keywords]
    cut = sorted(dense, reverse=True)[min(search.DENSE_TOP_K, len(dense)) - 1] if dense else None
    timeless = dense is not None and wants_current(slots)
    cycle = asked_cycle(slots.get("question") or "") if dense is not None else None
    said_n = search_terms.norm(said)
    ranked = []
    for i, (t, kw) in enumerate(zip(tables, keywords, strict=True)):
        d = (dense[i] if i < len(dense) else 0.0) if dense else None
        if kw == 0 and (d is None or d < cut):
            continue
        checks = search_support.check(t, slots)
        passed = sum(checks.values())
        failed = [k for k, ok in checks.items() if not ok]
        soft_failed = sum(k.split(":")[0] in search.SOFT_CHECKS for k in failed)
        score = (
            relevance(kw, name_similarity(query, t["name_n"]), d)
            + search.PASS_BONUS * passed
            - search.FAIL_PENALTY * (len(failed) - soft_failed)
            - search.SOFT_FAIL_PENALTY * soft_failed
            - (
                search.MODIFIER_PENALTY * len(unasked_modifiers(t, said))
                if search_rules.on("subset_modifiers")
                else 0.0
            )
            - (
                search.SURVEY_PENALTY
                if search_rules.on("survey_population") and _population_unmentioned(t, said_n)
                else 0.0
            )
            + (recency_bonus(t, slots) if timeless and search_rules.on("recency") else 0.0)
            + (cycle_bonus(t, cycle) if cycle and search_rules.on("cycle") else 0.0)
        )
        ranked.append({"table": t, "keyword": kw, "dense": d, "checks": checks, "score": score})
    ranked.sort(key=lambda r: (-r["score"], r["table"]["edition_order"], r["table"]["tbl_id"]))
    return ranked


def fold(ranked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for r in ranked:
        seen.setdefault(r["table"]["family_id"], r)
    return list(seen.values())


def table_area(target: str | None) -> str | None:
    """표의 대상이 지역이면 그 이름 ('서울·인천·경기'): 합계가 전국이 아니라 그 지역의 값이다."""
    parts = [p for p in search_terms.TARGET_PARTS.split(target or "") if p.strip()]
    found = [indicators.resolve_region(p) for p in parts]
    narrowed = all(r.get("status") == "ok" and r.get("kind") != "전국" for r in found)
    return target if found and narrowed else None


TABLES_WANTED = re.compile(r"통계|자료|데이터|현황")


def unasked_area(table: dict[str, Any], slots: dict[str, Any]) -> bool:
    """수를 묻는 질문이 지역을 말하지 않았는데 일부 지역만 담은 표인가.

    통계표를 찾는 질문이면 지역마다 나눈 표도 후보다.
    """
    question = slots.get("question") or ""
    if not table.get("target") or slots["conditions"].get("region") or slots.get("target"):
        return False
    if TABLES_WANTED.search(question) or indicators.find_regions(question):
        return False
    return table_area(table["target"]) is not None


def family_axes(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    def options(key: str) -> list[str]:
        values = {r[key] for r in rows if r[key] is not None}
        return sorted(values, key=lambda v: (v != "전체" and v != "계", v))

    axes = {"target": options("target"), "sex": options("sex")}
    editions = sorted({(-r["end_year"], r["start_year"], r["edition"]) for r in rows})
    axes["edition"] = list(dict.fromkeys(e for _, _, e in editions))
    return {k: v for k, v in axes.items() if len(v) > 1}


def choose(
    family: list[dict[str, Any]], slots: dict[str, Any]
) -> tuple[dict[str, Any], list[str], list[str]]:
    c = slots["conditions"]
    picked = [r for r in family if r["tbl_id"] == slots.get("tbl_id")]
    if picked:
        return picked[0], [], []
    axes = family_axes(family)
    missing = []
    rows = family

    if "target" in axes:
        raw = f"{slots.get('question', '')} {slots.get('target') or ''}"
        said = search_terms.norm(f"{synonyms.keyword_text(raw)} {raw} {c.get('region') or ''}")
        named = set(search_terms.mentioned_targets([r["target"] for r in rows], said))
        excluded = [v for w in slots.get("exclude") or [] for v in search_terms.variants(w)]
        named = {n for n in named if not (n and any(v in search_terms.norm(n) for v in excluded))}
        match = [r for r in rows if r["target"] in named]
        if slots.get("target_picked"):
            match = [r for r in rows if r["target"] == slots["target"]] or match
        if slots.get("target") == "전체":
            match = [r for r in rows if r["target"] == "전체"]
        if not match:
            missing.append("target")
            match = [r for r in rows if r["target"] == "전체"] or rows
        rows = match
    if "sex" in axes:
        want = {"남": "남", "여": "여", "전체": "계"}.get(c["sex"] or "")
        match = [r for r in rows if r["sex"] == want]
        if not match:
            if c["sex"] is None:
                missing.append("sex")
            match = [r for r in rows if r["sex"] == "계"] or rows
        rows = match
    edition = slots.get("edition")
    in_edition = [r for r in rows if r["edition"] == edition]
    rows = in_edition or rows
    if c.get("region_level"):
        rows = [r for r in rows if c["region_level"] in (r.get("region_levels") or [])] or rows

    notes = []
    year = c["year"]
    if year is None:
        best = min(rows, key=lambda r: (r["edition_order"], r["tbl_id"]))
    else:
        last = c["year_end"] or year
        covering = [r for r in rows if r["start_year"] <= year and last <= r["end_year"]]
        if covering:
            best = max(covering, key=lambda r: (r["end_year"] - r["start_year"], r["end_year"]))
        else:
            best = min(
                rows,
                key=lambda r: (
                    max(r["start_year"] - year, year - r["end_year"], 0),
                    r["edition_order"],
                ),
            )
            said = f"'{ref['expr']}'({year}년)" if (ref := slots.get("time_ref")) else f"{year}년"
            if last != year and best["start_year"] <= year <= best["end_year"]:
                notes.append(
                    f"{year}~{last}년을 모두 담은 판이 없어 {best['edition']}년 판을 골랐습니다"
                )
            else:
                notes.append(
                    f"{said}을 담은 판이 없어 가장 가까운 {best['edition']}년 판을 골랐습니다"
                )
    if edition and not in_edition:
        notes.append(f"고른 대상에는 {edition}년 판이 없어 {best['edition']}년 판을 골랐습니다")
    return best, missing, notes
