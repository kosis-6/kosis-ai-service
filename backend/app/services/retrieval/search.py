from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import time
from importlib import import_module
from typing import Any

from sqlalchemy import text

from app.services.language import timeref
from app.services.retrieval import search as search_module
from app.services.retrieval import slots as slot_parser  # noqa: F401
from app.services.retrieval import slots as slots_mod
from app.services.retrieval import synonyms as synonyms
from app.services.retrieval import vector_search
from app.services.retrieval.candidates import (
    search_catalog,
    search_ranking,
    search_refinement,
    search_support,
    search_terms,
)

logger = logging.getLogger(__name__)


startup_log = logging.getLogger("uvicorn.error")


FIELD_WEIGHTS = {"name": 1.0, "path": 0.6, "meta": 0.4}


NAME_WEIGHT = 0.3


PASS_BONUS = 0.08


FAIL_PENALTY = 0.15


SOFT_CHECKS = ("target", "class", "item", "sex", "spouse", "period")


REGION_SHORT = {name: aliases[0] for name, aliases in slots_mod.SIDO.items()}


CLASS_ALIAS = {
    "나이": "연령",
    "나이대": "연령",
    "연령대": "연령",
    "연령층": "연령",
    "연령계층": "연령",
    "학력": "교육정도",
    "국적": "국적",
    "부모국적": "국적",
    "부모의국적": "국적",
}


SURVEY_POPULATION = {
    "영주귀국사할린동포실태조사": ("사할린", "동포"),
    "고령친화용품제조업실태조사": ("고령친화", "노인용품", "용품", "실버"),
}


SURVEY_PENALTY = 0.1


SOFT_FAIL_PENALTY = 0.05


CENSUS_CYCLE = 5


PUBLISH_LAG = 2


MIN_SCORE = 0.45


AMBIGUOUS_GAP = 0.03


TOP_FAMILIES = 4


SUBSET_MODIFIERS = {
    "초혼": re.compile(r"초혼|처음\s*(?:한\s*)?결혼|첫\s*결혼"),
    "재혼": re.compile(r"재혼|다시\s*(?:한\s*)?결혼|두\s*번째\s*결혼"),
    "쌍태아": re.compile(r"쌍태아|쌍둥이|다태아"),
    "발생기준": re.compile(r"발생\s*기준"),
    "북한": re.compile(r"북한|탈북|새터민"),
}


MODIFIER_PENALTY = 0.03


DENSE_TOP_K = 50


KEYWORD_GATE = 0.5


KEYWORD_WEIGHT = 0.2


HYBRID_MIN_SCORE = 0.5


NOT_STATISTICS_OVERRIDE = 0.55


HYBRID_AMBIGUOUS_GAP = 0.005


RECENT_END_YEAR = 2020


RECENT_BONUS = 0.05


LONG_SPAN_YEARS = 10


LONG_SPAN_BONUS = 0.05


STALE_END_YEAR = 2008


STALE_PENALTY = 0.08


PAST = re.compile(r"옛날|예전|과거|당시|그때|그\s*시절|\d+\s*년대|\d+\s*년\s*" + timeref.AGO)


STOPWORDS = {
    "수", "통계", "통계표", "자료", "데이터", "현황", "관련", "표", "정보", "찾아줘", "알려줘",
    "보여줘", "몇", "명", "얼마", "얼마나", "몇명", "추이", "변화", "있어", "있나요",
}  # fmt: skip


SUFFIXES = ("한", "된", "을", "를", "의", "은", "는", "이", "가", "에", "별", "인", "자")


MIGRATION = re.compile(r"이동|전입|전출|이주|이사")


FEMALE_ONLY_TABLE = re.compile(r"여성|부인|출산율|출산률|모의연령|가임")


MALE_VALUES = frozenset({"남자", "남성", "남편"})


FEMALE_VALUES = frozenset({"여자", "여성", "아내"})


# 한 값을 성별로 나눈 칸의 끝 ('기대수명(출생시 기대여명) - 남'): 한 글자라 위 낱말로 잡히지 않는다
SEX_TAIL_VALUE = re.compile(r"[_\-]\s*(남|여)\s*$")


PROJECTION_TABLE = re.compile(r"추계|장래")


TABLES_SQL = """
SELECT s.tbl_id, s.org_id, s.table_name, s.survey_name, s.organization, s.period, s.path_texts,
       s.classifications, s.items, s.start_year, s.end_year, s.region_levels,
       s.prev_region_levels, s.sex_coverage, s.has_total, s.url, s.comments,
       f.family_id, f.family_name, f.target, f.sex, f.edition_order, f.edition, f.renamed_from
FROM catalog.table_meta s JOIN catalog.table_families f USING (tbl_id)
"""


_tables: list[dict[str, Any]] | None = None


_vectors: Any = None


# '입국연도가 2024년'의 항목 '2024년'. 입국연도별 표는 칸 이름이 '2024'라 글자로는 맞지 않는다
YEAR_ITEM = re.compile(r"^((?:19|20)\d{2})년?$")


PERIODS_SQL = """
SELECT s.tbl_id, s.start_year, s.end_year, f.edition
FROM catalog.table_meta s JOIN catalog.table_families f USING (tbl_id)
"""


VERSION_SQL = "SELECT count(*), max(loaded_at) FROM catalog.table_meta"


_periods_stale = False


_catalog_version: tuple | None = None


def mark_periods_stale() -> None:
    global _periods_stale
    _periods_stale = True


async def _check_reloaded() -> None:
    from app.services.statistics import lookup

    try:
        await asyncio.to_thread(lookup.refresh_if_reloaded)
    except Exception:
        logging.getLogger(__name__).warning("표 적재 상태 확인 실패", exc_info=True)


async def _refresh_periods(tables: list[dict[str, Any]]) -> None:
    from app.core.db import engine

    async with engine.connect() as conn:
        rows = (await conn.execute(text(PERIODS_SQL))).mappings().all()
    got = {r["tbl_id"]: r for r in rows}
    for t in tables:
        if (r := got.get(t["tbl_id"])) is not None:
            t["start_year"], t["end_year"] = r["start_year"], r["end_year"]
            t["edition"] = r["edition"]
    search_catalog._set_family_last_year(tables)


async def _catalog_changed() -> bool:
    from app.core.db import engine

    async with engine.connect() as conn:
        return tuple((await conn.execute(text(VERSION_SQL))).one()) != _catalog_version


async def _read_tables(order: list[str]) -> None:
    """표 정보와 벡터를 읽어 한꺼번에 바꾼다. 읽던 표는 앞 순서를 지켜, 바꾸기 전에 매긴
    임베딩 점수(표 순서대로인 목록)가 다른 표에 붙지 않게 한다"""
    global _tables, _vectors, _catalog_version
    from app.core.db import engine

    async with engine.connect() as conn:
        version = tuple((await conn.execute(text(VERSION_SQL))).one())
        rows = (await conn.execute(text(TABLES_SQL))).mappings().all()
        place = {tbl_id: n for n, tbl_id in enumerate(order)}
        rows = sorted(rows, key=lambda r: place.get(r["tbl_id"], len(place)))
        tables = await asyncio.to_thread(search_catalog.prepare, [dict(r) for r in rows])
        ids = [t["tbl_id"] for t in tables]
        vectors = await vector_search.load_matrix(conn, ids)
    if vectors is not None:
        vector_search.load_adapter(ids, vectors)
    _tables, _vectors, _catalog_version = tables, vectors, version


async def load_tables() -> list[dict[str, Any]]:
    global _periods_stale
    await _check_reloaded()
    if not _tables:
        _periods_stale = False
        await _read_tables([])
    elif _periods_stale:
        _periods_stale = False
        try:
            if await _catalog_changed():
                await _read_tables([t["tbl_id"] for t in _tables])
                startup_log.info("통계표 목록을 다시 읽음: 표 %d개", len(_tables))
            else:
                await _refresh_periods(_tables)
        except Exception:
            _periods_stale = True
            logging.getLogger(__name__).warning("통계표 목록 다시 읽기 실패", exc_info=True)
    return _tables


_value_index: dict[str, set[str]] | None = None


_value_index_for: list[dict[str, Any]] | None = None


def value_index(tables: list[dict[str, Any]]) -> dict[str, set[str]]:
    global _value_index, _value_index_for
    if _value_index is None or _value_index_for is not tables:
        idx: dict[str, set[str]] = {}
        for t in tables:
            for c in t.get("classifications") or []:
                key = f"{t['tbl_id']}|{c.get('id') or c.get('name')}"
                for v in search_terms.rank_values(c):
                    if v and (nv := search_terms.norm(v)):
                        idx.setdefault(nv, set()).add(key)
        _value_index, _value_index_for = idx, tables
    return _value_index


VALUE_LIKE_MIN = 20


VALUE_LIKE_RATIO = 5


_value_like: dict[str, bool] = {}


_value_like_for: list[dict[str, Any]] | None = None


def value_like(tables: list[dict[str, Any]], word: str) -> bool:
    global _value_like_for
    if _value_like_for is not tables:
        _value_like.clear()
        _value_like_for = tables
    vs = search_terms.variants(word)
    key = vs[-1]
    if key not in _value_like:
        in_name = sum(search_terms._found(vs, t["name_n"]) for t in tables)
        only_value = sum(
            search_terms._found(vs, t["meta_n"]) and not search_terms._found(vs, t["name_n"])
            for t in tables
        )
        _value_like[key] = only_value >= max(VALUE_LIKE_MIN, VALUE_LIKE_RATIO * in_name)
    return _value_like[key]


def _brief(t: dict[str, Any]) -> dict[str, Any]:
    return {
        "tbl_id": t["tbl_id"],
        "table_name": t["table_name"],
        "survey_name": t["survey_name"],
        "edition": t["edition"],
        "url": t["url"],
    }


def find(
    tables: list[dict[str, Any]],
    slots: dict[str, Any],
    allow_clarify: bool = True,
    dense: list[float] | None = None,
    scope_by_llm: bool = False,
    *,
    ranked_family_limit: int = 0,
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": None, "reason": None, "slots": slots, "table": None}
    if slots["query_type"] == "not_statistics" and scope_by_llm:
        slots["query_type"] = "find_table"
        slots.setdefault("fixes", []).append(
            {
                "key": "query_type",
                "from": "not_statistics",
                "to": "find_table",
                "reason": "LLM 검토가 범위를 판정",
            }
        )
    if slots["query_type"] == "not_statistics":
        top_dense = max(dense, default=0.0) if dense else None
        if top_dense is None or top_dense < NOT_STATISTICS_OVERRIDE:
            return {**result, "status": "not_statistics", "reason": "통계표를 찾는 질문이 아닙니다"}
        slots["query_type"] = "find_table"
        slots.setdefault("fixes", []).append(
            {"key": "query_type", "from": "not_statistics", "to": "find_table",
             "reason": f"임베딩 1위 {top_dense:.3f} ≥ {NOT_STATISTICS_OVERRIDE}"}
        )  # fmt: skip

    ranked = search_module.rank(tables, slots, dense)
    families = search_ranking.fold(ranked)
    if ranked_family_limit:
        result["ranked_families"] = families[:ranked_family_limit]
    if dense is None:
        gap = AMBIGUOUS_GAP
        in_scope = bool(families) and (scope_by_llm or families[0]["score"] >= MIN_SCORE)
    else:
        gap = HYBRID_AMBIGUOUS_GAP
        in_scope = bool(families) and (scope_by_llm or max(dense) >= HYBRID_MIN_SCORE)
    result["retrieval"] = "keyword" if dense is None else "hybrid"
    result["candidates"] = [
        {
            **_brief(r["table"]),
            "score": round(r["score"], 3),
            "keyword": round(r["keyword"], 3),
            "dense": None if r["dense"] is None else round(r["dense"], 3),
            "checks": r["checks"],
        }
        for r in ranked[:10]
    ]
    if not in_scope:
        return {
            **result,
            "status": "out_of_scope",
            "reason": "질문에 맞는 통계표를 찾지 못했습니다",
        }

    near = families[:TOP_FAMILIES]
    asked = [f for f in near if not search_ranking.unasked_area(f["table"], slots)] or near
    families[:TOP_FAMILIES] = [*asked, *(f for f in near if f not in asked)]
    top = families[0]
    others = [search_refinement._family_brief(f) for f in families[1:TOP_FAMILIES]]
    result["other_families"] = others
    if (
        allow_clarify
        and not slots["conditions"].get("region")
        and search_catalog.OUR_PLACE.search(slots.get("question") or "")
        and (sido := search_catalog.SIDO_PREFIX.match(top["table"]["table_name"]))
    ):
        shape = top["table"]["table_name"][sido.end() :].strip()
        same = [
            f
            for f in families[:30]
            if (m := search_catalog.SIDO_PREFIX.match(f["table"]["table_name"]))
            and f["table"]["table_name"][m.end() :].strip() == shape
        ]
        if len(same) > 1:
            result["options"] = [
                {"family_id": f["table"]["family_id"], "family_name": f["table"]["family_name"],
                 "score": round(f["score"], 3), **_brief(f["table"])}
                for f in same[:17]
            ]  # fmt: skip
            return {**result, "status": "ambiguous", "reason": search_catalog.REGION_ASK}
    if len(asked) > 1 and top["score"] - asked[1]["score"] < gap:
        # 점수가 거의 같은 묶음은 사용자에게 거기서 거기로 보여 되묻지 않는다.
        # 조건 ✘가 적고 ✔가 많은 묶음을 고르고, 같으면 점수 순 (= 원래 1위)
        close = [f for f in asked if top["score"] - f["score"] < gap]
        best = max(close, key=search_refinement._condition_fit)
        result["close_families"] = [
            {"family_id": f["table"]["family_id"], "family_name": f["table"]["family_name"],
             "score": round(f["score"], 3), "checks": f["checks"]}
            for f in close
        ]  # fmt: skip
        if best is not top:
            chosen = best["table"]["family_id"]
            rest = [search_refinement._family_brief(top), *others]
            result["other_families"] = [o for o in rest if o["family_id"] != chosen]
        top = best

    return search_refinement.finish(
        result, tables, top["table"]["family_id"], top["score"], allow_clarify
    )


async def prepare_query(
    question: str, trace: dict[str, Any]
) -> tuple[dict[str, Any], list[float] | None]:
    """검색 조건과 원문·재작성 문장의 임베딩 점수를 함께 준비한다."""
    start = time.perf_counter()

    async def timed(coro: Any) -> tuple[Any, float]:
        value = await coro
        return value, time.perf_counter()

    (slots, parsed_at), (dense, embedded_at) = await asyncio.gather(
        timed(slot_parser.extract(question, trace)), timed(search_module.dense_scores(question))
    )
    rewrite = (slots.get("search_query") or "").strip()
    trace["embedding"] = {"question": dense is not None, "rewrite": None}
    if dense is not None and rewrite and rewrite != question.strip():
        dense2, embedded_at = await timed(search_module.dense_scores(rewrite))
        trace["embedding"]["rewrite"] = dense2 is not None
        if dense2 is not None:
            dense = search_ranking.mean_scores(dense, dense2)
    search_support.ground_conditions(slots)
    trace["timings"] = {
        "slots_ms": round((parsed_at - start) * 1000),
        "embed_ms": round((embedded_at - start) * 1000),
    }
    return slots, dense


async def search(
    question: str, trace: dict[str, Any] | None = None, allow_clarify: bool = True
) -> dict[str, Any]:
    trace = {} if trace is None else trace
    slots, dense = await prepare_query(question, trace)
    ready = time.perf_counter()
    tables = await load_tables()
    search_support.ground_target(slots, tables)
    result = find(
        tables, slots, allow_clarify, dense, scope_by_llm=vector_search.get_settings().llm_pick
    )
    searched = time.perf_counter()
    from app.services.retrieval import llm_pick

    result = await llm_pick.review(question, result, tables, trace)
    trace["timings"].update(
        search_ms=round((searched - ready) * 1000),
        llm_pick_ms=round((time.perf_counter() - searched) * 1000),
    )
    return result


def _print(result: dict[str, Any]) -> None:
    keep = {k: v for k, v in result.items() if k not in ("candidates", "slots")}
    print(json.dumps(keep, ensure_ascii=False, indent=2))
    print("\n후보 상위:")
    for c in result.get("candidates", [])[:5]:
        dense = "-" if c["dense"] is None else f"{c['dense']:.3f}"
        print(
            f"  {c['score']:.3f} (키워드 {c['keyword']:.3f} · 임베딩 {dense})"
            f" {c['table_name']} ({c['edition']}) {c['checks']}"
        )


_MOVED = {
    "CYCLE_BONUS": "app.services.retrieval.candidates.search_ranking",
    "REGION_ASK": "app.services.retrieval.candidates.search_catalog",
    "TARGET_PARTS": "app.services.retrieval.candidates.search_terms",
    "_set_family_last_year": "app.services.retrieval.candidates.search_catalog",
    "age_coverage": "app.services.retrieval.candidates.search_catalog",
    "asked_cycle": "app.services.retrieval.candidates.search_ranking",
    "check": "app.services.retrieval.candidates.search_support",
    "choose": "app.services.retrieval.candidates.search_ranking",
    "confirmed_guesses": "app.services.retrieval.candidates.search_refinement",
    "contrast_words": "app.services.retrieval.candidates.search_terms",
    "cycle_bonus": "app.services.retrieval.candidates.search_ranking",
    "dense_scores": "app.services.retrieval.candidates.search_ranking",
    "dict_terms": "app.services.retrieval.candidates.search_ranking",
    "finish": "app.services.retrieval.candidates.search_refinement",
    "fold": "app.services.retrieval.candidates.search_ranking",
    "ground_conditions": "app.services.retrieval.candidates.search_support",
    "ground_target": "app.services.retrieval.candidates.search_support",
    "keyword_query": "app.services.retrieval.candidates.search_terms",
    "keyword_scores": "app.services.retrieval.candidates.search_terms",
    "mean_scores": "app.services.retrieval.candidates.search_ranking",
    "mentioned_targets": "app.services.retrieval.candidates.search_terms",
    "name_similarity": "app.services.retrieval.candidates.search_ranking",
    "norm": "app.services.retrieval.candidates.search_terms",
    "prepare": "app.services.retrieval.candidates.search_catalog",
    "query_tokens": "app.services.retrieval.candidates.search_terms",
    "rank": "app.services.retrieval.candidates.search_ranking",
    "recency_bonus": "app.services.retrieval.candidates.search_ranking",
    "relevance": "app.services.retrieval.candidates.search_ranking",
    "resolve": "app.services.retrieval.candidates.search_refinement",
    "status": "app.services.retrieval.candidates.search_catalog",
    "stem": "app.services.retrieval.candidates.search_terms",
    "table_area": "app.services.retrieval.candidates.search_ranking",
    "unasked_area": "app.services.retrieval.candidates.search_ranking",
    "value_keys": "app.services.retrieval.candidates.search_terms",
    "variants": "app.services.retrieval.candidates.search_terms",
    "wants_current": "app.services.retrieval.candidates.search_ranking",
    "warm_up": "app.services.retrieval.candidates.search_catalog",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    _print(asyncio.run(search(" ".join(sys.argv[1:]) or "2024년 부산 시군구별 혼인 귀화자 수")))
