"""검색 단계에서 받은 조건을 통계 조회 대상으로 변환한다."""

from __future__ import annotations

import contextvars
import re

from app.services import qa
from app.services.observability import flow, progress
from app.services.retrieval import search_answer
from app.services.statistics import indicators, lookup
from app.services.table_binding import band, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer
from app.services.table_binding.dynamic.columns import dynamic_selection

MAX_ATTEMPTS = 5


MAX_FETCH_AT_ONCE = 3


MAX_CELL_LLM = 3


MAX_RECELL = 1


SPLIT_OPS = ("rank", "compare", "list")


_cell_llm_budget: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar(
    "cell_llm_budget", default=None
)


_recell_budget: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar(
    "recell_budget", default=None
)


HANDOFF_STATUSES = ("ok", "partial_match")


WHOLE_COUNTRY = {"전국", "우리나라", "한국", "대한민국", "국내"}


def spouse_not_sex(parsed: dict, understanding: dict) -> bool:
    """표 찾기가 배우자 조건(spouse: 외국인 아내 · 외국인 남편)을 읽었고 성별은 비워 뒀는데
    질문 이해가 성별을 남 · 여로 둔 경우, 질문 단위 조건(parsed)의 성별을 '계'로 되돌린다.
    '외국인 여성과 결혼한 사람들'의 '여성'은 배우자이지 성별 조건이 아니다.

    표 계산 조건(to_parsed) · 지표별 계산 · 나누기(cross_indicator) · 화면의 조건 표시가 모두
    parsed 를 다시 읽으므로, 한 곳만 고치면 다음 단계가 '여'를 되살린다. 그래서 표 계산의
    입구에서 parsed 를 한 번 고친다 (제자리에서 바꾼다)"""
    cond = understanding.get("conditions") or {}
    spouse = understanding.get("spouse")
    if (
        not spouse
        or cond.get("sex") not in (None, "", "계")
        or parsed.get("sex") not in ("남", "여")
    ):
        return False
    before = parsed["sex"]
    parsed["sex"] = "계"
    parsed.pop("split_sex", None)
    parsed.setdefault("corrections", []).append(
        f"sex: '{before}' → '계' (배우자 조건 '{spouse}'의 성별 낱말)"
    )
    return True


def to_parsed(understanding: dict, parsed: dict, *, question: str = "") -> tuple[dict, dict]:
    cond = understanding.get("conditions") or {}
    q = dict(parsed)
    diff: dict = {}

    def put(key, value):
        before = parsed.get(key)
        if before not in (None, [], "") and before != value:
            diff[key] = [before, value]
        q[key] = value

    kind = parsed.get("type")
    if kind in (None, "other", "parse_error"):
        kind = q["type"] = "trend" if cond.get("year_end") else "value"
    region = cond.get("region")
    if region and len(parsed.get("regions") or []) <= 1:
        if dynamic_schema._norm(region) in WHOLE_COUNTRY:
            put("regions", ["전국"])
        else:
            found = indicators.resolve_region(region)
            if found.get("status") == "ok":
                put("regions", [found["display"]])
    year, year_end = cond.get("year"), cond.get("year_end")
    if year is not None:
        if kind == "trend":
            if year_end:
                put("start_year", year)
                put("end_year", year_end)
            elif (understanding.get("time_ref") or {}).get("open_end"):
                put("start_year", year)
        else:
            put("year", year_end or year)
    if cond.get("sex") in ("남", "여") and not qa.HOUSEHOLD_MEMBER_GENDER.search(question):
        put("sex", cond["sex"])
    age = understanding.get("age")
    bands = (
        (age.get("bands") or [[age["lo"], age.get("hi")]])
        if age and age.get("lo") is not None
        else None
    )
    if bands and qa.correction._generation_read_as_age(question, bands):
        age = None  # 'N세대'(세대구성)를 N세로 읽었다 ('1세대 가구' → 1세)
    if age and age.get("lo") is not None:
        put("ages", bands)
        if age.get("basis"):
            q["age_group"] = {
                "expr": age.get("expr"),
                "range": " · ".join(
                    indicators.age_label(tuple(b))
                    for b in (age.get("bands") or [[age["lo"], age.get("hi")]])
                ),
                "basis": age["basis"],
            }
    if not parsed.get("level") and cond.get("region_level") in ("시도", "시군구"):
        q["level"] = cond["region_level"]
    return q, diff


def drop_guessed_year(question: str, understanding: dict, q: dict) -> bool:
    cond = understanding.get("conditions") or {}
    if cond.get("year") is not None or cond.get("year_end") is not None:
        return False
    if not q.get("year") or qa._says_year(question):
        return False
    q["year"] = None
    return True


def without_regions(words: list[str]) -> list[str]:
    return [w for w in words if not indicators.find_regions(w)]


def attempt_list(target: dict, q: dict) -> list[dict]:
    cands = target.get("candidates") or []
    picked = next((c for c in cands if c.get("picked")), None)
    years = [y for y in (q.get("year"), q.get("start_year"), q.get("end_year")) if y]
    out: list[dict] = []

    def add(entry: dict) -> None:
        if entry["tbl_id"] not in {e["tbl_id"] for e in out}:
            out.append(entry)

    def covers(e: dict) -> bool:
        lo, hi = e.get("start_year"), e.get("end_year")
        return lo is not None and hi is not None and lo <= min(years) and max(years) <= hi

    if picked:
        add({**picked, "kind": "picked"})
        if years and not covers(picked):
            checks = {k: v for k, v in picked["checks"].items() if k not in ("year", "period")}
            for e in picked.get("editions") or []:
                if covers(e):
                    add({**picked, **e, "checks": checks, "editions": [], "kind": "edition"})
    for c in cands:
        if c is not picked:
            add({**c, "kind": "other"})
    return out[:MAX_ATTEMPTS]


ITEM_CHECK = "item:"


EXACT_SKIP = "검토가 고른 표를 '모두 충족'으로 봄"


NO_CHECKS_SKIP = "고른 표가 아닌데 확인한 조건이 없음"


# 계산 기록(trace["dynamic"])의 실패 종류 (step["skip_kind"]). 값 없는 실패 입구
# (ask_session.failed_retryable)가 다시 할 행동을 고를 때 본다 (문장만으로는 칸과 무관한 실패도
# '칸 다시'로 간다). 종류가 없는 실패는 칸 실패로 본다
SKIP_CHECKS = "checks"  # 통계표 찾기 조건 ✘


SKIP_CELLS = "cells"  # 질문 조건을 표 칸에 잇지 못함


SKIP_MISSING = "missing"  # 칸은 이었는데 값이 비공개 · 결측


SKIP_TABLE = "table"  # 표가 질문과 맞지 않음 (추계 · 기간 · 여러 표 · 모집단)


SKIP_PLAN = "plan"  # 계산 계획 문제 (거를 지표가 없음)


def _band_on_table(tbl_id: str, question: str) -> bool:
    """질문의 구간 · 정의어를 이 표의 칸으로 만들 수 있는가"""
    try:
        dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
        title = lookup._table(tbl_id).get("tbl_nm") or ""
    except Exception:
        return False
    return bool(band.find([question], dims, region_dim, title))


AVERAGE_ITEM = re.compile(r"^평균|률$|율$|비$|지수$")


def _asked_in_items(tbl_id: str, question: str) -> bool:
    """질문이 말한 통계가 이 표의 항목 이름 그대로인가. 물은 가구의 수('다문화가구 수' ↔
    '다문화가구_계')이거나 평균 · 비율처럼 이름만으로 무엇인지 정해지는 값('평균 가구원 수')"""
    households = dynamic_schema.HOUSEHOLD_ASK.search(
        question
    ) and not dynamic_schema.PERSON_ASK.search(question)
    try:
        dims, _, _ = dynamic_indicator.schema(tbl_id)
    except Exception:
        return False
    items = dims[0].codes.values() if dims and dims[0].no == 0 else ()
    names = {
        dynamic_schema._norm(
            dynamic_selection.TOTAL_TAIL.sub("", dynamic_schema.UNIT_TAIL.sub("", name).strip())
        )
        for name in items
    }
    said = dynamic_schema._norm(question)
    return any(
        len(n) >= 4
        and n in said
        and bool((households and n.endswith("가구")) or AVERAGE_ITEM.search(n))
        for n in names
    )


def skip_reason(
    entry: dict, picked_exact: bool, parsed: dict | None = None, multi: bool = False
) -> str | None:
    failed = [
        k
        for k, ok in (entry.get("checks") or {}).items()
        if not ok
        and not dynamic_answer._age_check(k, parsed or {})
        and not k.startswith(ITEM_CHECK)
    ]
    if failed:
        return f"통계표 찾기 조건 불충족 ({', '.join(failed)})"
    if multi:
        return None
    if entry["kind"] == "other":
        if not entry.get("checks"):
            return NO_CHECKS_SKIP
        if picked_exact:
            return EXACT_SKIP
    return None


# handoff_notice 가 붙이는 연령 안내 한 문장
# ("'미성년'은(는) 0~18세으로 계산했습니다 (민법 19세 미만)")
AGE_NOTICE = re.compile(r"(?:^|\.\s*)'[^']+'은\(는\) [^.]*?으로 계산했습니다 \([^)]*\)")


def handoff_notice(entry: dict, understanding: dict, combine: dict, found_notice) -> str | None:
    found_notice = search_answer.without_failed(found_notice)
    lines = [found_notice] if entry["kind"] == "picked" and found_notice else []
    lines += list(entry.get("notes") or [])
    age = understanding.get("age") or {}
    if age.get("basis") and age.get("lo") is not None:
        label = " · ".join(
            indicators.age_label(tuple(b))
            for b in (age.get("bands") or [[age["lo"], age.get("hi")]])
        )
        lines.append(f"'{age.get('expr')}'은(는) {label}으로 계산했습니다 ({age['basis']})")
    if oos := combine.get("out_of_scope"):
        lines.append(f"{', '.join(oos)}은(는) 인구 통계가 아니라 답하지 못했습니다")
    return ". ".join(line.rstrip(". ") for line in lines if line) or None


def answered_scope(h: dict) -> dict:
    """안내에 쓸 계획의 combine. 계획이 지표를 모두 범위 밖으로 봤는데 표를 찾아 질문 전체를
    계산하면 그 판단이 틀렸다: 답한 지표를 '인구 통계가 아니라 답하지 못했다'고 적지 않는다"""
    combine = h.get("combine") or {}
    planned = (h.get("plan") or {}).get("indicators") or []
    if planned and all(i.get("scope") == "out" for i in planned):
        return {**combine, "out_of_scope": []}
    return combine


async def compute_from_handoff(
    question: str, parsed: dict, found: dict, trace: dict
) -> dict | None:
    """검색에서 선택한 표와 항목으로 계산한다."""
    progress.now(progress.COMPUTE)
    spouse_not_sex(parsed, (found.get("handoff") or {}).get("understanding") or {})
    h = found.get("handoff")
    if not h:
        return await dynamic_indicator.answer(question, parsed, found, trace)
    trace.setdefault("dynamic", [])
    if h.get("status") not in HANDOFF_STATUSES or not h.get("targets"):
        return None
    _cell_llm_budget.set([MAX_CELL_LLM])
    _recell_budget.set([MAX_RECELL])
    targets = h["targets"]
    target = targets[0]
    if len(targets) > 1:
        if not parsed.get("scoped_age_ratio"):
            return await dynamic_indicator.multi_answer(question, parsed, found, trace)
        target = {
            "candidates": [
                candidate
                for side in targets
                if not side.get("together")
                for candidate in side.get("candidates") or []
            ]
        }
    res = await dynamic_indicator._compute_target(question, parsed, found, target, trace)
    from app.services.calculation import multi_indicator

    if res and _share_answered_as_count(question, res):
        # 비중(%)을 물었는데 건수로 낸 답은 다른 지표다 (답 판정을 못 받아도 내보내지 않는다)
        unit = (res.get("result") or {}).get("unit")
        why = f"비중을 물었는데 건수({unit})로 계산됨"
        trace["dynamic"].append({"skip": why, "skip_kind": SKIP_PLAN})
        flow.add("표 칸으로 계산", "버림", why)
        return None
    if res and multi_indicator.TOP_REGION_OF.search(question):
        if "value" in (res.get("result") or {}) and "ranking" not in (res.get("result") or {}):
            trace["dynamic"].append(
                {"skip": "'가장 많은 지역의 값'인데 거르는 지표가 없음", "skip_kind": SKIP_PLAN}
            )
            return None
    return res


SHARE_WORDS = re.compile(r"차지하")


COUNT_WORDS = re.compile(
    r"몇\s*(?:명|건|가구|쌍|개|곳)(?!\s*꼴)"
    r"|(?:수|인구|건수|가구)\s*(?:는|가|를|은)?\s*(?:몇|얼마|\?|$)"
)


def _share_answered_as_count(question: str, res: dict) -> bool:
    """비율 · 비중(%)만 묻고 수는 묻지 않았는데 답의 단위가 건수인가"""
    if res.get("status") != "ok" or res.get("clarification"):
        return False
    unit = re.sub(r"[\s()]", "", str((res.get("result") or {}).get("unit") or ""))
    if unit not in dynamic_schema.COUNT_UNITS:
        return False
    asks_share = dynamic_schema.PCT_ASK.search(question) or SHARE_WORDS.search(question)
    return bool(asks_share) and not COUNT_WORDS.search(question)


async def multi_answer(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    from app.services.calculation import multi_indicator

    res = await multi_indicator.answer(question, parsed, found, trace)
    out = [
        str(t.get("span") or t.get("search") or "")
        for t in (found.get("handoff") or {}).get("targets") or []
        if t.get("scope") == "out"
    ]
    if res and res.get("status") == "ok" and (out := [s for s in out if s]):
        # 계획이 범위 밖으로 둔 대상은 계산하지 않는다. 말없이 빼지 않고 알린다 (질문 분해 2단계)
        from app.services.qa import asked

        res["answer"] = f"{res.get('answer') or ''}\n※ {asked.out_note(out)}"
        res["also_missing"] = res.get("also_missing") or out[0]
        if isinstance(res.get("result"), dict):
            res["result"]["left_out"] = out
    return res


def _target_understanding(u: dict, target: dict) -> dict:
    cond = dict(u.get("conditions") or {})
    own = target.get("conditions") or {}
    for key in ("region", "region_level", "year", "year_end", "sex"):
        if own.get(key) not in (None, "", []):
            cond[key] = own[key]
    # 질문 전체의 항목 · 분류 중 이 지표의 말에 든 것만 이 지표의 조건이다
    # ('강아지나 고양이 키우는 집'의 '강아지'는 '강아지 키우는 집'의 조건)
    said = dynamic_schema._norm(f"{target.get('span') or ''} {target.get('question') or ''}")
    for key in ("items", "classes"):
        cond[key] = [v for v in cond.get(key) or [] if dynamic_schema._norm(str(v)) in said]
    out = {**u, "conditions": cond}
    if target.get("unsaid_age") and not own.get("age_text"):
        out["age"] = None
    if text := own.get("age_text"):
        bands = qa.extract_ages(str(text))
        if bands:
            lo, hi = bands[0]
            out["age"] = {"expr": str(text), "lo": lo, "hi": hi, "basis": None}
    return out


def _mark_broader(res: dict | None, broad: list[tuple[str, str]]) -> dict | None:
    """질문 조건보다 넓은 칸(조정 이혼 → 재판이혼)으로 답하고 밝혔음을 답에 남긴다.
    판정 고리가 이것을 밝힌 대안으로 본다 (ask_session._disclosed_change)"""
    if broad and res and res.get("status") == "ok" and isinstance(res.get("result"), dict):
        res["result"]["broader"] = [{"asked": a, "cell": c} for a, c in broad]
    return res
