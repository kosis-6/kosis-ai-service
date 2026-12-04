"""동적 통계의 결과와 계산 근거를 답변으로 변환한다."""

from __future__ import annotations

import re

from app.services import qa
from app.services.retrieval import search_answer
from app.services.statistics import lookup
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.candidates import dynamic_choices, dynamic_handoff

AGE_KEYS = ("age_dim", "age_total", "age_min")


def _without_age(src: dict) -> dict:
    return {k: v for k, v in src.items() if k not in AGE_KEYS}


AXIS_WORD = re.compile(r"([가-힣]{2,})별(?=로|\s|$|[?.!,]|의|은|는|구성|비중|비율)")


OTHER_AXES = {"남녀", "연령", "연령대", "나이", "시도", "시군구", "지역", "읍면동", "연도", "년도"}


def _asked_axis(question: str) -> str | None:
    for m in AXIS_WORD.finditer(question):
        if m.group(1) not in OTHER_AXES:
            return m.group(1)
    return None


def _composition(
    spec: dict, src: dict, plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], question: str
) -> dict | None:
    q = dynamic_schema._norm(question)
    for d in dims:
        if d.no == 0 or not d.total():
            continue
        stem = dynamic_schema._norm(re.sub(r"(별|구분)$", "", d.name))
        if len(stem) >= 2 and stem in q:
            out = _without_age(src) if d is plan.age_dim else dict(src)
            out["filters"] = {k: v for k, v in src.get("filters", {}).items() if k != d.col}
            out.update(parts_dim=f"c{d.no}", parts_total=d.total())
            rest = [c for c in d.codes if c != d.total()]
            if dynamic_indicator.part_within_whole(src, d.col, rest, d.total()):
                return None
            return {
                **spec,
                "unit": "%",
                "kind": "composition",
                "formula": "항목별 값 ÷ 합계 × 100",
                "sources": [out],
            }
    return None


LAST_YEAR_KINDS = ("value", "compare", "rank", "composition")


MAX_TABLES = 3


# 칸 고르기 LLM 이 한 분류의 칸 여럿을 고른 계산: 저장해 둘 칸 하나(forced)로는 다시 만들 수 없어
# 계산 방법 캐시에 남기지 않는다
TOGETHER_BY = "cell_llm_together"


TOGETHER_OPS = ("compare", "sum")


async def answer(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    recs = (found.get("recommendations") or [])[:MAX_TABLES]
    if found.get("together"):
        return None
    if found.get("status") != "ok":
        misses = [[k for k, ok in (c.get("checks") or {}).items() if not ok] for c in recs]
        if found.get("status") != "partial_match" or not any(
            m and all(_age_check(k, parsed) for k in m) for m in misses
        ):
            return None
    steps = trace.setdefault("dynamic", [])
    slots, first_ask = found.get("parsed") or {}, None
    population_mismatch = None
    for card in recs:
        tbl_id = card.get("tbl_id")
        if not tbl_id:
            continue
        checks = (card.get("checks") or {}).items()
        failed = [k for k, ok in checks if not ok and not _age_check(k, parsed)]
        if failed:
            steps.append(
                {
                    "tbl_id": tbl_id,
                    "skip": f"통계표 찾기 조건 불충족 ({', '.join(failed)})",
                    "skip_kind": dynamic_handoff.SKIP_CHECKS,
                }
            )
            continue
        res, ask = await dynamic_indicator._try(
            tbl_id,
            card.get("org_id"),
            question,
            parsed,
            trace,
            {},
            {**slots, "table_name": card.get("tbl_nm")},
            search_answer.without_failed(found.get("notice")),
        )
        if res is not None:
            if (res.get("result") or {}).get("population_limit"):
                population_mismatch = population_mismatch or res
                continue
            await dynamic_indicator._remember(parsed, tbl_id, {}, res)
            return res
        if ask is not None and first_ask is None:
            first_ask = (card, ask)
    if first_ask is None:
        return population_mismatch
    card, ask = first_ask
    return dynamic_choices.ask_answer(
        question, parsed, card["tbl_id"], card.get("tbl_nm") or card["tbl_id"], ask
    )


def _age_check(key: str, parsed: dict) -> bool:
    if not parsed.get("ages"):
        return False
    word = key.split(":", 1)[1] if ":" in key else key
    return "연령" in word or "나이" in word or bool(qa.extract_ages(word) or lookup.parse_age(word))


TOP_N = re.compile(r"(?:top|상위)\s*(\d+)|(\d+)\s*(?:위|개|가지)까지", re.I)


def _set_code(spec: dict, col: str, code: str) -> dict:
    src = dict(spec["sources"][0])
    if col == "item_id":
        src["item_id"] = code
        if any("item_id" in over for over in (src.get("by_sex") or {}).values()):
            src.pop("by_sex")
    else:
        src["filters"] = {**(src.get("filters") or {}), col: code}
    return {**spec, "sources": [src]}


def _decimals(v) -> int:
    text = repr(v)
    return (
        len(text.split(".")[1]) if isinstance(v, float) and "." in text and "e" not in text else 0
    )
