"""표 메타데이터의 적재, 캐시와 자료 기간을 관리한다."""

from __future__ import annotations

import re
import time
from typing import Any

from app.services.llm import search_llm
from app.services.retrieval import search, synonyms, vector_search
from app.services.retrieval.candidates import search_terms


def has_year_value(t: dict[str, Any], year: str) -> bool:
    """표가 그 해를 분류 값(입국연도 · 귀화연도 같은 칸)으로 가졌는가.
    이름이 정확히 그 해인 칸만 본다"""
    names = {search_terms.norm(i["name"]) for i in t.get("items") or []}
    values = t.get("values_n", ())
    return any(k in names or k in values for k in (year, f"{year}년"))


def _set_family_last_year(tables: list[dict[str, Any]]) -> None:
    fam_last: dict[str, int] = {}
    for t in tables:
        k = t.get("family_id") or t["tbl_id"]
        if t.get("end_year") is not None:
            fam_last[k] = max(fam_last.get(k, t["end_year"]), t["end_year"])
    for t in tables:
        t["family_last_year"] = fam_last.get(t.get("family_id") or t["tbl_id"], t.get("end_year"))


def _set_sex_tables(tables: list[dict[str, Any]]) -> None:
    """성별마다 표가 따로인 통계: 같은 대상 · 같은 판의 성별 → 표 (남 · 여가 다 있을 때만)"""
    groups: dict[tuple, dict[str, str]] = {}
    for t in tables:
        if t.get("sex"):
            key = (t["family_id"], t["target"], t["edition"])
            groups.setdefault(key, {}).setdefault(t["sex"], t["tbl_id"])
    for t in tables:
        found = groups.get((t.get("family_id"), t.get("target"), t.get("edition"))) or {}
        t["sex_tables"] = found if t.get("sex") and {"남", "여"} <= found.keys() else None


def prepare(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tables = []
    for r in rows:
        t = dict(r)
        classes = t["classifications"] or []
        folders = [p.rsplit(">", 1)[0] for p in t["path_texts"] or []]
        t["name_n"] = search_terms.norm(t["table_name"])
        t["path_n"] = search_terms.norm(" ".join([t["survey_name"], *folders]))
        t["class_n"] = [search_terms.norm(c["name"]) for c in classes]
        t["meta_n"] = search_terms.norm(
            " ".join(
                [c["name"] for c in classes]
                + [v for c in classes for v in search_terms.rank_values(c) if v]
                + [i["name"] for i in t["items"] or []]
            )
        )
        t["values_n"] = {
            k for c in classes for v in c.get("values") or [] for k in search_terms.value_keys(v)
        }
        labels = [v for c in classes for v in c.get("values") or []] + [
            i["name"] for i in t["items"] or []
        ]
        named = {k.removesuffix("수") for name in labels for k in search_terms.value_keys(name)}
        shown = [v for c in classes for v in c.get("values") or c.get("sample_values") or []]
        tails = {
            m[1] for name in [*shown, *labels] if (m := search.SEX_TAIL_VALUE.search(name or ""))
        }
        t["male_value"] = bool(named & search.MALE_VALUES) or "남" in tails
        t["female_value"] = bool(named & search.FEMALE_VALUES) or "여" in tails
        t["age_cov"] = age_coverage(
            t["name_n"], t["class_n"], t["meta_n"], t.get("table_name") or ""
        )
        t["words"] = search_terms.word_set(
            [t["table_name"]]
            + [c["name"] for c in classes]
            + [v for c in classes for v in search_terms.rank_values(c) if v]
            + [i["name"] for i in t["items"] or []]
        )
        tables.append(t)
    _set_family_last_year(tables)
    _set_sex_tables(tables)
    return tables


RAW_AGE_RANGE = re.compile(r"(\d+)\s*세?\s*[~\-]\s*(?:만\s*)?(\d+)\s*세")


OUR_PLACE = re.compile(r"우리\s*(?:구|군|시|동네)|동네")


REGION_ASK = "어느 지역인지 알려 주세요"


SIDO_PREFIX = re.compile(
    r"(서울특별시|부산광역시|대구광역시|인천광역시|광주광역시|대전광역시|울산광역시|세종특별자치시|경기도|강원(?:특별자치)?도|"
    r"충청북도|충청남도|전라북도|전북특별자치도|전라남도|경상북도|경상남도|제주특별자치도)\s*"
)


def age_coverage(
    name_n: str, class_n: list[str], meta_n: str, raw_name: str = ""
) -> tuple[int, int | None] | None:
    if m := RAW_AGE_RANGE.search(raw_name):
        return (int(m[1]), int(m[2]))
    text = name_n + " " + " ".join(class_n)
    if m := re.search(r"(\d+)세이상", text):
        return (int(m[1]), None)
    if m := re.search(r"(\d+)[~\-](\d+)세", text):
        return (int(m[1]), int(m[2]))
    if "연령" in text or "각세" in text or "연령" in meta_n:
        return (0, None)
    if "고령자" in text or "고령인구" in text or "노인" in text:
        return (65, None)
    return None


async def warm_up() -> None:
    start = time.perf_counter()
    try:
        tables = await search.load_tables()
        await vector_search.warm_up()
    except Exception as e:
        search.startup_log.warning(
            "검색 데이터 미리 읽기 실패 → 첫 /search에서 다시 읽음: %s: %s", type(e).__name__, e
        )
        return
    search.startup_log.info(
        "검색 데이터 준비: 표 %d개, 표 벡터 %s, %.1f초",
        len(tables), "있음" if search._vectors is not None else "없음(키워드 검색만)",
        time.perf_counter() - start,
    )  # fmt: skip


def status() -> dict[str, Any]:
    return {
        "tables": len(search._tables or []),
        "vectors": search._vectors is not None,
        "embedding_backend": vector_search.get_settings().embedding_backend,
        "retrieval": "hybrid" if search._vectors is not None else "keyword",
        "adapter": vector_search.adapter_loaded(),
        "morph": synonyms.morph_backend(),
        "search_llm": search_llm.provider(),
        "search_llm_fallback": search_llm.falling_back(),
    }
