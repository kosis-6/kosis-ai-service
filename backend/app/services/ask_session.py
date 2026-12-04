import asyncio
import contextlib
import copy
import json
import logging
import math
import re
import time
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.agent import replan, report_offer, report_router
from app.core.config import get_settings
from app.prompts.qa import FOLLOW_SYSTEM, RESTATE_SYSTEM, TALK_SPLIT_SYSTEM
from app.services import (
    agegroup,
    agent_action,
    answer_judge,
    answer_summary,
    ask_followup,
    charts,
    conversations,
    cross_indicator,
    dialog,
    dynamic_indicator,
    figure,
    flow,
    indicators,
    llm_calls,
    lookup,
    multi_indicator,
    prefetch,
    progress,
    qa,
    question_clarify,
    refusal,
    reports,
    search,
    search_llm,
    slots,
    substitute,
    table_check,
    table_guide,
    timeref,
    understand_merged,
)
from app.services import asked as asked_mod
from app.services.hcx_client import RATE_LIMIT_CODE, HcxClient, HcxError
from app.services.josa import josa
from app.services.log_redaction import mask, redact
from app.services.memory_cache import MISSING, MemoryCache
from app.services.qa.patterns import LATEST as LATEST_WORD
from app.services.qa.patterns import SEX_SPLIT, SEX_TOTAL

logger = logging.getLogger(__name__)

SESSION_FOR = timedelta(hours=1)
TURNS_FOR = timedelta(days=30)
STATE_CACHE = MemoryCache("chat_state", maxsize=2048, ttl=3600)
RECENT = 10
REPLY_MAX_CHARS = 25
FOLLOW_MAX_TOKENS = 512

DETAIL = "detail"
SOURCE = "source"
CHAT = "chat"
NEW, CHANGE, CHART, SUMMARY, REPLY, UNCLEAR, REPORT = (
    "new",
    "change",
    "chart",
    "summary",
    "reply",
    "unclear",
    "report",
)
TABLES = "tables"
ASK_INDICATOR = "asked_place"
REGION_RETRY_STATUSES = ("missing_data", "no_region_level")
TYPES = {"value", "trend", "compare", "rank", "composition"}
CHART_VIEWS = charts.VIEWS
NO_CONDITIONS = {"other", "parse_error", None}

# 순서대로 본다: '막대그래프'는 bar, 모양을 말하지 않은 '그래프로'는 chart(직전 차트의 기본 모양).
# '증감 막대 · 누적 막대'는 bar보다 먼저, '지도로 그려'는 chart보다 먼저 본다
CHART_WORDS = {
    "table": re.compile(r"표\s*로|표\s*형태|표로\s*정리|테이블"),
    "pyramid": qa.patterns.PYRAMID_WORDS,
    "stack": re.compile(
        r"(?:누적|쌓은|쌓아\s*올린)\s*(?:(?:가로|세로)\s*)?(?:막대|그래프|차트)(?:\s*그래프)?"
        r"|쌓아서?(?=\s*(?:보여|그려|볼))"
    ),
    "change": re.compile(
        r"(?:증감|늘고\s*준|변화량|증감폭)\s*(?:막대|그래프|차트)"
        r"|증감\s*으로(?=\s*(?:보여|그려|바꿔|볼))"
    ),
    "bar": re.compile(r"막대(?![하한])"),
    "line": re.compile(r"꺾은\s*선|선\s*그래프|라인|(?<![가-힣])선\s*으로"),
    "pie": re.compile(r"원\s*그래프|원형|파이|도넛"),
    "scatter": re.compile(r"산점도|산포도|스캐터"),
    "map": re.compile(r"(?<![가-힣])지도(?![가-힣])|지도\s*(?:로|에|위|상)"),
    "chart": re.compile(r"그래프|차트|시각화|그림\s*으로|그려"),
}
CHART_REQUEST = re.compile(
    r"보여|바꿔|바꾸|그려|볼래|볼\s*수|보고|줘|주세요|내놔|시각화"
    r"|(?:로|으로|그래프|차트|표|막대)\s*(?:는|은|도|요|가능)?\s*[?.!~]*$"
)
CHART_INSTEAD = re.compile(r"말고|대신|아니고|아니라")
CHART_MAX_CHARS = 40
# 차트 말을 지운 나머지가 이런 말뿐이어야 그림만 바꾸는 요청이다. 무엇이든 조건이 남으면
# ('남자만' · '상위 5개만' · '비율로' …) 변경 추출에 맡긴다 (빼는 말 목록 방식은 목록에 없는
# 조건을 버린다)
_CHART_FILLER = (
    r"그럼|그러면|그렇다면|혹시|이거|그거|이걸|그걸|이것|그것|이건|그건|지금|이번엔|이번에는"
    r"|(?:이|그|위|앞선|직전)?\s*결과|다시|한\s*번|좀|형태|모양|말고|대신|아니고|아니라"
    r"|묶음|묶은|나란한|나란히"
)
_CHART_VERB = (
    r"보여(?:줘요?|주세요|줄래요?|줄|주라|봐)?|바꿔(?:서|줘요?|주세요|줄래요?|줄|봐)?|바꿀|바꾸어"
    r"|그려(?:서|줘요?|주세요|줄래요?|줄)?|볼래요?|볼|보고|싶어요?|싶은데|봐요?"
    r"|해(?:서|줘요?|주세요|줄래요?|줄|봐)?|줘요?|주세요|줄래요?|주라"
    r"|내놔(?:요|봐)?|내\s*줘요?|내\s*주세요"
    r"|가능(?:해요?|할까요?|한가요?)?|수|있어요?|있나요|있을까요?|돼요?|되나요|될까요?|변경|전환"
)
_CHART_PARTICLE = r"으로|로|는|은|도|요|가|을|를|에|서|이"
CHART_ONLY_REST = re.compile(rf"(?:{_CHART_FILLER}|{_CHART_VERB}|{_CHART_PARTICLE}|[\s?.!~,])*")
# 모양을 정하지 않는 차트 말 ('표 말고 그래프로'의 '표'). '통계표'의 표는 아니다
CHART_NOUN = re.compile(r"(?<![가-힣])표")
CHART_NAMES = {
    "line": "꺾은선 그래프",
    "bar": "막대그래프",
    "parts": "구성비 막대그래프",
    "pie": "원그래프",
    "change": "증감 막대그래프",
    "scatter": "산점도",
    "map": "지도",
    "group": "묶음 막대그래프",
    "stack": "누적 막대그래프",
    "pyramid": "인구 피라미드",
}
CHART_CANNOT = {
    "line": "꺾은선은 연도별 추이에만 씁니다",
    "bar": "두 지표는 단위가 달라 한 막대그래프에 놓지 않습니다",
    "pie": f"원그래프는 전체를 나눈 구성비(항목 {charts.MAX_PARTS}개까지)에만 씁니다",
    "change": "증감 막대는 연도별 추이에만 씁니다",
    "scatter": (
        f"산점도는 여러 지역({charts.MIN_SCATTER_POINTS}곳 이상)의 두 지표를"
        " 함께 본 결과에만 씁니다"
    ),
    "map": f"지도는 시도나 시군구마다 값이 있는 결과({charts.MIN_MAP_REGIONS}곳 이상)에만 씁니다",
    "stack": "누적 막대는 지역별 · 연령대별로 남녀를 나눈 사람 수에만 씁니다",
    "pyramid": "인구 피라미드는 지역 하나의 연령대별 남녀 인구에만 씁니다",
}
# 그래프 종류를 정하는 보기 (막대 · 꺾은선 · 표는 차트 종류에 따라 이름이 달라진다)
NAMED_VIEWS = ("pie", "change", "scatter", "map", "stack", "pyramid")
# 막대로 보면 이름이 달라지는 차트 (꺾은선 → 막대, 인구 피라미드 → 남녀 묶음 막대)
BAR_OF = {"line": "bar", "pyramid": "group"}
SUMMARY_REQUEST = re.compile(
    r"^\s*((한|두|세)\s*줄로|짧게|간단히|간단하게|간략히)?\s*(요약|정리)\s*"
    r"(좀\s*)?(해\s*(줘요?|주세요|줄래요?|봐요?|주라)?|부탁\s*(해요?|합니다|드려요)?)?\s*[.!?~]*$"
)
SEX_WORDS = re.compile(r"남자|여자|남성|여성|남녀|(?<![구특])성별")

LABELS = {"indicator": "지표", "regions": "지역", "period": "기간", "sex": "성별"}

_locks: dict[str, asyncio.Lock] = {}


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return f"A_{uuid4().hex[:12]}"


def same_owner(state: dict, user_id: int | None) -> bool:
    if "user_id" not in state:
        return False
    owner = state["user_id"]
    return owner is None or owner == user_id


def _lock(session_id: str) -> asyncio.Lock:
    if len(_locks) > 1000:
        for key in [k for k, lock in _locks.items() if not lock.locked()]:
            _locks.pop(key, None)
    return _locks.setdefault(session_id, asyncio.Lock())


def has_period(question: str) -> bool:
    return bool(
        ask_followup.has_explicit_year(question)
        or timeref.RECENT_N_YEARS.search(question)
        or timeref.N_YEARS_AGO.search(question)
        or ask_followup.FROM_PAST.search(question)
        or any(word in question for word, _ in timeref.WORDS)
    )


def sources_of(question: str, parsed: dict) -> dict[str, str]:
    return {
        "indicator": "user",
        "regions": "user" if parsed.get("regions") else "default",
        "period": "user" if has_period(question) else "default",
        "sex": "user"
        if parsed.get("sex") not in (None, "계") or SEX_WORDS.search(question)
        else "default",
    }


def _pair_when(pair: list) -> str:
    """묶음 하나의 시점 ('2020년(서울)' · '2020년 3월(서울)')"""
    month = f" {qa._month_label(*pair[2])}" if len(pair) > 2 else ""
    return f"{pair[1]}년{month}({pair[0]})"


def period_text(c: dict) -> str | None:
    start, end = c.get("start_year"), c.get("end_year")
    if c.get("dated_months") and start and end and (months := c.get("months")):
        return f"{start}년 {months[0]}월~{end}년 {months[1]}월"
    if c.get("type") == "trend" and start and end:
        return f"{start}~{end}년" if start != end else f"{start}년"
    if c.get("type") == "rank" and c.get("change_from") and c.get("year"):
        return f"{c['change_from']}년 → {c['year']}년"
    if len(pairs := c.get("pairs") or []) > 1:
        return " · ".join(_pair_when(p) for p in pairs)
    if c.get("year") and len(months := c.get("months_each") or []) == 1:
        m0, m1 = months[0]
        return f"{c['year']}년 {m0}월" if m0 == m1 else f"{c['year']}년 {m0}~{m1}월"
    return f"{c['year']}년" if c.get("year") else None


def applied(
    conditions: dict, sources: dict[str, str], *, include_regions: bool = True
) -> list[dict[str, str]]:
    if conditions.get("type") in NO_CONDITIONS:
        return []
    regions = conditions.get("regions") or []
    if not regions and conditions.get("type") == "rank":
        regions = [f"{conditions.get('sido') or '전국'} {conditions.get('level') or '시도'}별"]
    values = {
        "indicator": ", ".join(conditions.get("indicators") or [])
        or qa.birth_ratio_label(conditions.get("indicator"), conditions.get("birth_ratio_base")),
        "regions": ", ".join(regions) if include_regions else None,
        "period": period_text(conditions),
        "sex": conditions.get("sex"),
    }
    return [
        {"name": LABELS[key], "value": str(value), "source": sources.get(key, "default")}
        for key, value in values.items()
        if value
    ]


def _clear_period_questions(conditions: dict) -> None:
    asked = {
        k: v
        for k, v in (conditions.get("asked") or {}).items()
        if k in ("survey", "survey_missing", "registered_population")
    }
    if asked:
        conditions["asked"] = asked
    else:
        conditions.pop("asked", None)


def _clear_dated_months(conditions: dict) -> None:
    if conditions.pop("dated_months", False):
        conditions.pop("months", None)


def effective(parsed: dict, result: dict) -> dict:
    c = {k: v for k, v in parsed.items() if k not in ("corrections", "raw")}
    series = next((r["series"] for r in qa._leaves(result) if r.get("series")), None)
    if result.get("status") == "ok" and series:
        c["start_year"], c["end_year"] = series[0]["year"], series[-1]["year"]
        c["year"] = c["end_year"]
        _clear_period_questions(c)
    elif result.get("status") == "ok" and result.get("year"):
        c["year"] = result["year"]
        if "ranking" in result:
            c["change_from"] = result.get("change_from")
        if (c.get("asked") or {}).get("latest") and not result.get("as_of"):
            # '최신'을 그해 연간 값으로 답했다: 이어 묻는 말도 그해로 ('시도별 인구 순위' 뒤의
            # '부산은?'이 최신 달 값으로 바뀌지 않게). 월 값으로 답했으면 최신 그대로
            c["asked"] = {**c["asked"], "latest": False}
    if sex_not_split(parsed, result):
        c["sex"] = "계"
    return c


def sex_not_split(parsed: dict, result: dict) -> bool:
    leaves = qa._leaves(result) if result.get("status") == "ok" else []
    spec = parsed.get("dynamic_spec") or {}
    if spec.get("kind") == "ratio" and (spec.get("fixed") or {}).get("sex") == parsed.get("sex"):
        return False
    return (
        parsed.get("sex") in ("남", "여")
        and bool(leaves)
        and all(r.get("sex") == "계" for r in leaves)
    )


def inherited_notice(conditions: dict, sources: dict[str, str]) -> str | None:
    parts = [
        f"{row['name']} {row['value']}"
        for row in applied(conditions, sources)
        if row["source"] == "inherited"
    ]
    return f"앞 질문의 조건을 이어받았습니다: {', '.join(parts)}" if parts else None


def _names(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return [str(v).strip() for v in values if v and str(v).strip()]


def _same_region(a: str, b: str) -> bool:
    """같은 지역인가. 둘 다 찾으면 지역 코드로 본다: 글자로만 보면 '부산'과 '부산 해운대구'를
    같은 곳으로 봐 '부산 전체도 같이'가 더해지지 않는다. 못 찾으면 글자가 서로 들어 있는지로"""
    found = [indicators.resolve_region(x) for x in (a, b)]
    if all(f.get("status") == "ok" and f.get("region_code") for f in found):
        return found[0]["region_code"] == found[1]["region_code"]
    a, b = a.replace(" ", ""), b.replace(" ", "")
    return a in b or b in a


def _year(value: Any) -> int | None:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= 2100 else None


def _without_gender(term: str, sex: str) -> str:
    word = qa.GENDER_WORDS[sex].pattern
    return re.sub(rf"(?<![가-힣])(?:{word})\s*", "", term, count=1).strip()


# 성별 말만으로 된 지표 이름 ('남자 여자' · '남녀'): 남 · 여 나눠 보기이지 따로 볼 지표가 아니다
SEX_ONLY_TERM = re.compile(r"(?:남녀|남자|여자|남성|여성|성별|[\s,·와과및랑])+")


def _without_sex_only_measures(c: dict) -> None:
    """남 · 여 나눠 보기 답에 성별 말만으로 된 지표가 따로 남아 있으면 버린다. 첫 질문의 질문
    분해가 '남자 여자'를 빠진 대상으로 세어 표 계산 지표(남자인구수)로 채우면, 이어 묻기가 그
    지표를 따로 다시 묻느라(_measures_apart) 남 · 여 나눠 보기를 잃었다"""
    measures = c.get("measure_conditions")
    if not (c.get("split_sex") and isinstance(measures, dict)):
        return
    drop = [
        name
        for name, m in measures.items()
        if SEX_ONLY_TERM.fullmatch(name or "") or SEX_ONLY_TERM.fullmatch(m.get("term") or "")
    ]
    if not drop:
        return
    c["measure_conditions"] = {k: v for k, v in measures.items() if k not in drop} or None
    if c.get("indicators"):
        c["indicators"] = [n for n in c["indicators"] if n not in drop] or None


def apply_changes(conditions: dict, changes: dict) -> tuple[dict, set[str]]:
    c = copy.deepcopy(conditions)
    changed: set[str] = set()
    _without_sex_only_measures(c)

    if name := (changes.get("indicator") or "").strip():
        c["indicator"] = indicators.canonical_name(name) or name
        c["term"] = name
        for key in (
            "ages",
            "age_group",
            "age_note",
            "housing_condition",
            "unsupported",
            "share_of",
            "aggregate",
            "group",
            "by",
            "indicators",
            "measure_conditions",
        ):
            c.pop(key, None)
        if c["indicator"] not in qa.BIRTH_RATIO_OPPOSITE:
            c.pop("birth_ratio_base", None)
        if c.get("type") == "causal" and "type" not in changes:
            # 원인을 묻던 앞 질문 뒤 '그럼 이혼 건수라도': 원인 유형이 남으면 다시 거절한다
            c["type"] = "value"
        changed.add("indicator")

    if (
        c.get("indicator") in qa.BIRTH_RATIO_OPPOSITE
        and (base := changes.get("birth_ratio_base")) is not None
    ):
        c["birth_ratio_base"] = base
        changed.add("indicator")

    region = changes.get("regions")
    if isinstance(region, dict) and (names := _names(region.get("value"))):
        current = list(c.get("regions") or [])
        op = region.get("op")
        if op == "add":
            current += [n for n in names if not any(_same_region(n, r) for r in current)]
        elif op == "remove":
            current = [r for r in current if not any(_same_region(n, r) for n in names)]
        else:
            current = names
        c["regions"] = current
        pairs = c.get("pairs") or []
        for key in ("group", "aggregate", "sub_area", "ungrounded_region", "pairs"):
            c.pop(key, None)
        if pairs and op in ("add", "remove"):
            _keep_pairs(c, pairs, current)
        changed.add("regions")

    year, start, end = (_year(changes.get(k)) for k in ("year", "start_year", "end_year"))
    if changes.get("latest") is True:
        # 기간을 비우면 계산이 자료 마지막 해로 답한다 (새 질문의 '요즘 …'과 같게). 예측을 묻던
        # 앞 질문의 표시를 지운다: 남으면 다시 '예측할 수 없습니다'로 답한다
        c["year"] = c["start_year"] = c["end_year"] = None
        if c.pop("prediction", None) and c.get("type") == "trend":
            c["type"] = "value"
        changed.add("period")
    elif start or end:
        c["start_year"] = start or c.get("start_year") or c.get("year")
        c["end_year"] = end or c.get("end_year") or c.get("year")
        if c["start_year"] and c["end_year"] and c["start_year"] > c["end_year"]:
            c["start_year"], c["end_year"] = c["end_year"], c["start_year"]
        c["year"] = c["end_year"] or c.get("year")
        changed.add("period")
    elif year:
        c["year"], c["start_year"], c["end_year"] = year, None, None
        changed.add("period")
    if (months := changes.get("months_each")) and isinstance(months, list):
        if c.get("dated_months") and not (start or end):
            # '2024년 1월부터 2025년 3월까지' 뒤 '6월은?': 두 해는 연월 범위의 것이라 함께 푼다
            # (남기면 추이가 된다). 그 달은 끝 연도의 달로 본다
            c["start_year"] = c["end_year"] = None
        _clear_dated_months(c)
        c["months_each"] = [list(m) for m in months]
        c["months"] = None
        changed.add("period")
    if "period" in changed:
        _clear_period_questions(c)
        _clear_dated_months(c)
        c.pop("time_refs", None)
        c.pop("years_said", None)
        c.pop("pairs", None)  # 묶음마다 연도가 달랐다: 기간을 바꾸면 한 기간으로
    if "indicator" in changed or "regions" in changed:
        for key in ("movement_route", "movement_routes", "movement_reason", "movement_ratio"):
            c.pop(key, None)

    if changes.get("split_sex") is True and (changes.get("type") or c.get("type")) != "composition":
        # '성별로 나눠서': 첫 질문의 '남녀 각각'과 같게 합계 대신 남 · 여를 따로 계산한다
        c["sex"], c["split_sex"] = "계", True
        changed.add("sex")
    elif changes.get("sex") in ("계", "남", "여"):
        old_sex = c.get("sex")
        if changes["sex"] == "계" and old_sex in ("남", "여"):
            term = c.get("term") or c.get("indicator") or ""
            if not dynamic_indicator.PCT_ASK.search(term):
                c["term"] = _without_gender(term, old_sex)
        c["sex"] = changes["sex"]
        c.pop("split_sex", None)  # 한 성별을 고르면 나눠 보기를 그만둔다
        if c.get("by") == qa.patterns.AGE_SEX and c["sex"] != "계":
            # 인구 피라미드 뒤의 '남자만': 그 성별의 연령대별 인구
            c["by"], c["age_step"] = "age", c.get("age_step") or 5
        changed.add("sex")

    if (bands := changes.get("ages")) and isinstance(bands, list):
        # 새 질문 경로의 이어받기(inherit)와 같게: 연령 구간을 바꾸고 지표 이름을 기준 말로
        c["ages"] = [list(band) for band in bands]
        if c.get("type") == "composition" and c.get("by") in (None, "age", qa.patterns.AGE_SEX):
            # 연령대별 인구 뒤의 '20대는?': 그 연령의 인구 (남녀로 나눈 답이었으면 남녀로)
            c["type"], c["split_sex"] = "value", c.get("by") == qa.patterns.AGE_SEX
            c["by"] = None
            c.pop("age_step", None)
        # 출생 연도(born)도 지운다: 남으면 계산이 출생 연도로 연령을 다시 정해 바꾼 연령을 버린다
        # (11/29 PR 검토 #250: '1990년생 서울 인구' → '20대는?'이 다시 33세 값)
        for key in ("age_group", "age_note", "born"):
            c.pop(key, None)
        if c.get("indicator"):
            c["term"] = c["indicator"]
        changed.add("ages")

    if changes.get("type") in TYPES:
        c["type"] = changes["type"]
        if changes.get("by") or c.get("by") == qa.patterns.AGE_SEX:
            c["by"] = changes.get("by")
        if c.get("by") != qa.patterns.AGE_SEX:
            c.pop("age_step", None)
        changed.add("view")
    if isinstance(changes.get("top"), int) and 0 < changes["top"] <= 300:
        c["top"] = changes["top"]
        changed.add("view")
    if isinstance(changes.get("ascending"), bool):
        c["ascending"] = changes["ascending"]
        changed.add("view")
    if changes.get("level") in ("시도", "시군구"):
        if changes["level"] != c.get("level"):
            # 단위만 바꾼 말('시도별로는?'): 앞 질문의 범위를 지운다. 범위 계산은 within(시 안의
            # 구)을 단위보다 먼저 보고, sido 가 남으면 시도 순위가 그 시도 한 곳이 된다.
            # 범위를 함께 말하면 아래에서 그 말대로
            if "within" not in changes:
                c["within"] = None
            if changes["level"] == "시도" and "sido" not in changes:
                c["sido"] = None
        c["level"] = changes["level"]
        changed.add("view")
    if "sido" in changes and (changes["sido"] is None or isinstance(changes["sido"], str)):
        c["sido"] = changes["sido"] or None
        changed.add("view")
    if "within" in changes and (changes["within"] is None or isinstance(changes["within"], str)):
        c["within"] = changes["within"] or None
        changed.add("view")

    if changed and "type" not in changes:
        _retype(c, changed)
    if c.get("type") not in qa.PAIR_KINDS or "view" in changed:
        # 순위 · 추이로 바꿨거나 지역 단위 · 범위를 바꿨다('시도별로는?'): 묶음은 지역 몇 곳의
        # 값 질문 조건이다
        c.pop("pairs", None)
    if changed and (measures := c.get("measure_conditions")):
        c["measure_conditions"] = {
            name: apply_changes(measure, changes)[0] for name, measure in measures.items()
        }
    return c, changed


def _keep_pairs(c: dict, pairs: list, regions: list[str]) -> None:
    """묶음(지역마다 다른 해)에서 지역을 빼거나 더했다: 남은 지역은 제 해를 지킨다
    ('2020년 서울 · 2025년 부산' → '부산 빼고' = 2020년 서울). 더한 지역은 묶음의 가장 최근 해"""
    latest = max(p[1] for p in pairs)
    kept = [p for p in pairs if any(_same_region(p[0], x) for x in regions)]
    added = [[x, latest] for x in regions if not any(_same_region(x, p[0]) for p in kept)]
    now = kept + added
    if not now:
        return
    c["year"] = max(p[1] for p in now)
    if len({qa.pair_period(p) for p in now}) > 1:
        c["pairs"] = now
    elif len(now[0]) > 2:
        c["months_each"] = [list(now[0][2])]


def _retype(c: dict, changed: set[str]) -> None:
    kind = c.get("type")
    if kind == "composition" or not ({"regions", "period"} & changed):
        return
    if kind == "rank" and "regions" not in changed:
        return
    count = len(c.get("regions") or [])
    span = bool(c.get("start_year") and c.get("end_year") and c["start_year"] != c["end_year"])
    if span:
        c["type"] = "trend"
    elif count > 1:
        c["type"] = "compare"
    elif count == 1:
        c["type"] = "value"
    elif "regions" in changed:
        c["type"] = "rank"
    else:
        c["type"] = "value"


CONTEXT_YEAR = [
    (re.compile(r"전년도|전년|(?:그|직)\s*전\s*해|이전\s*해|직전\s*연도|한\s*해\s*전"), -1),
    (re.compile(r"다음\s*해|이듬해|다음\s*연도|익년|한\s*해\s*(?:뒤|후)"), 1),
]
FULL_YEAR = re.compile(rf"(?:19|20)\d{{2}}{slots.NOT_YEAR_TAIL}")
YEAR_ONLY_REPLY = re.compile(
    rf"\s*{slots.YEAR.pattern}\s*(?:년도?\s*)?(?:(?:으로|로)\s*)?(?:은|는|도|만)?\s*(?:이?요)?"
    r"(?:\s*(?:보여|알려|바꿔)\s*(?:줘요?|주세요))?\s*[?.!]*"
)
# 기간 말을 빼고 남은 말이 이것뿐이면 기간만 바꾸는 말이다 ('12월은?', '2026년 상반기로 보여줘')
PERIOD_REPLY_REST = re.compile(
    r"(?:(?:으로|로)\s*)?(?:은|는|도|만)?\s*(?:이?요)?(?:\s*(?:보여|알려|바꿔)\s*(?:줘요?|주세요))?\s*[?.!]*"
)


def month_reply(question: str) -> dict | None:
    """달(과 연도)만 바꾸는 말 → 바꿀 조건 ('12월은?', '2026년 12월은?', '상반기는?', '3분기는?').
    새 질문의 달은 코드(qa.months_asked)가 읽는다: 이어 묻는 말도 같은 코드로 읽는다"""
    months = qa.months_asked(question)
    if not months:
        return None
    rest = qa.MONTH_SPAN.sub(" ", question)
    rest = qa.QUARTER.sub(" ", qa.MONTH_ONE.sub(" ", rest))
    for word in qa.HALF:
        rest = rest.replace(word, " ")
    changes: dict = {"months_each": months}
    if year := re.search(rf"{slots.YEAR.pattern}\s*년도?", rest):
        changes["year"] = int(year[1])
        rest = rest.replace(year[0], " ")
    return changes if PERIOD_REPLY_REST.fullmatch(" ".join(rest.split())) else None


BIRTH_RATIO_REVERSE_REPLY = re.compile(r"\s*(?:그럼\s*|그러면\s*)?반대(?:로)?(?:는|도)?\s*[?.!]*")
BIRTH_RATIO_COUNT_REPLY = re.compile(
    rf"\s*(?:그럼\s*|그러면\s*)?(?P<count>{qa.BIRTH_RATIO_COUNT})\s*명"
    r"\s*(?:당|으로|[을를]?\s*기준(?:으로)?)(?:은|는|도)?\s*[?.!]*"
)


def follow_year(question: str, conditions: dict, today: date | None = None) -> int | None:
    q = timeref.COMPARE_BASE.sub(" ", question)
    if FULL_YEAR.search(q) or slots.decades(q):
        return None
    base = conditions.get("end_year") or conditions.get("year")
    for pattern, step in CONTEXT_YEAR:
        if pattern.search(q):
            return int(base) + step if base else None
    ref = timeref.resolve(q, today)
    return ref.year if ref and not ref.open_end else None


def recent_years(question: str) -> int | None:
    """숫자 연도 없는 후속 질문에서 '최근 N년'이나 'N년 동안'의 N을 찾는다."""
    if FULL_YEAR.search(question):
        return None
    for ref in timeref.find(question):
        if ref["kind"] in ("recent", "span") and ref.get("n"):
            return ref["n"]
    span = SPAN_TO.search(question)
    if span and PERIOD_CUE.search(question) and 1 < int(span[1]) <= 50:
        return int(span[1])
    return None


def with_recent(conditions: dict, changed: set[str], n: int) -> tuple[dict, set[str]]:
    """조건을 '자료 마지막 해를 포함한 N개 해' 추이로 (계산 단계가 asked.recent로 표마다 센다)"""
    c = copy.deepcopy(conditions)
    c["asked"] = {**(c.get("asked") or {}), "recent": n}
    c.pop("time_refs", None)
    c.pop("pairs", None)  # 묶음마다 연도가 달랐다: 최근 N년이면 한 기간으로
    _clear_dated_months(c)
    c["start_year"] = c["end_year"] = None
    if c.get("type") in ("value", "compare"):
        c["type"] = "trend"
    if measures := c.get("measure_conditions"):
        c["measure_conditions"] = {
            name: with_recent(measure, set(), n)[0] for name, measure in measures.items()
        }
    return c, changed | {"period"}


AGE_REPLY_TAIL = re.compile(
    r"\s*(?:까지\s*)?(?:사람(?:들)?|인구)?\s*(?:으로|로)?\s*(?:은|는|도|만|이?요)?\s*"
    r"(?:(?:보여|알려|바꿔)\s*(?:줘요?|주세요)|어때요?)?"
    r"\s*[?.!~]*"
)


def age_only_change(question: str, conditions: dict) -> dict | None:
    if (
        conditions.get("indicator") != "총인구"
        or conditions.get("type") not in ("value", "trend", "compare", "rank")
        or any(
            conditions.get(k)
            for k in ("cross", "indicators", "dynamic_spec", "unsupported", "housing_condition")
        )
    ):
        return None
    text = re.sub(r"^만\s*", "", agegroup.native_to_digits(question).strip())
    spans = qa.age_spans(text)
    if not spans and (single := agegroup.SINGLE_AGE.match(text)):
        age = int(single[1])
        spans = [(0, single.end(), [age, age])]
    if len(spans) != 1:
        return None
    start, end, band = spans[0]
    if start or not AGE_REPLY_TAIL.fullmatch(text[end:]):
        return None
    changed = {**conditions, "ages": [band], "term": "총인구"}
    for key in ("age_group", "age_note", "born"):
        changed.pop(key, None)
    if note := qa.decade_part_note(question):
        changed["age_note"] = note
    return changed


VIEW_WORDS = {
    "추이",
    "변화",
    "비교",
    "순위",
    "구성",
    "구성비",
    "통계",
    "수치",
    "그래프",
    "차트",
    "표",
}


def names_indicator(question: str, parsed: dict) -> bool:
    question = qa.without_survey(question)
    if (
        qa.birth_sex_ratio_reference(question)
        or indicators.find_in_text(question)
        or PEOPLE_WORDS.search(question)
    ):
        return True
    compact = question.replace(" ", "")
    words = [parsed.get("term"), parsed.get("indicator")]
    return any(_says_word(w, compact) for w in words)


def _says_word(word: Any, compact: str) -> bool:
    if not isinstance(word, str) or not word.strip() or word.strip() in VIEW_WORDS:
        return False
    if dynamic_indicator._without_age_words(agegroup.native_to_digits(word)) in ("", "로", "으로"):
        return False
    return word.replace(" ", "") in compact


# '혼인도 알려줘' · '그럼 이혼은?'처럼 낱말 하나만 말한 후속 질문
SUBJECT_ONLY = re.compile(
    r"\s*(?:그럼|그러면|그렇다면|그리고|혹시)?\s*(?P<word>[가-힣]{2,}?)\s*"
    r"(?:은|는|도|이|가|만|이요|요)?\s*"
    r"(?:(?:알려|보여|해)\s*(?:줘요?|주세요|줄래요?)|어때요?|몇\s*(?:명|건)(?:이야|이에요|인가요)?|얼마야)?"
    r"\s*[?.!~]*\s*"
)
# 낱말 하나로 물어도 볼 통계가 아닌 말 (지역 · 기간 · 성별 · 연령 · 보는 방식은 따로 본다)
NOT_SUBJECT = {
    "거기", "여기", "그곳", "이곳", "그거", "이거", "전체", "합계", "평균", "비율", "비중",
    "증가율", "감소율", "증감률", "변화율", "결과", "요즘", "최근", "작년", "올해", "재작년",
    "내년", "남녀", "성별", "연령", "나이", "지역", "시도", "시군구", "요약", "정리", "출처",
    "근거", "기준", "이유", "원인", "숫자", "단위", "자세히", "전국", "우리나라", "한국", "국내",
    "읍면동", "상위", "하위", "꼴찌", "최고", "최저", "최대", "최소", "남아", "여아", "아들",
}  # fmt: skip
# '몇명이야?' · '얼마야?' · '어때?'는 볼 통계가 아니라 묻는 말 (붙여 쓰면 통째로 낱말로 잡힌다)
ASKING_WORD = re.compile(r"^(?:몇|얼마|어때|어떻|어떤|어느|어디|언제|누구|뭐|무엇|무슨|왜)")


def said_other_subject(question: str, regions: list[str] | None = None) -> str | None:
    """사전이 모르는 낱말 하나만 말한 후속 질문이면 그 낱말 ('혼인도 알려줘' → '혼인').
    그 낱말이 볼 통계라 앞 지표를 몰래 이어받지 않는다 (출생아 수 뒤 '사망자도 알려줘').
    regions: HCX가 지역으로 읽은 이름 ('서울은?'의 '서울'은 지역)"""
    if not (said := SUBJECT_ONLY.fullmatch(question.strip())):
        return None
    word = said["word"]
    if not _is_subject(word) or any(word in str(r) or str(r) in word for r in regions or []):
        return None
    return word


def _is_subject(word: str) -> bool:
    """볼 통계를 가리키는 낱말인가 (지역 · 기간 · 성별 · 연령 · 보는 방식 · 묻는 말이 아님)"""
    return not (
        word in NOT_SUBJECT
        or ASKING_WORD.match(word)
        or word in VIEW_WORDS
        or word.endswith("별")
        or any(pattern.search(word) for pattern in CHART_WORDS.values())
        or NEW_VIEW.search(word)
        or SEX_WORDS.search(word)
        or qa.resolved_ages(word)
        or timeref.find(word)
        or indicators.find_regions(word)
    )


# '… 통계 찾아줘' · '… 통계표 보여줘' · '… 통계'
STATS_WANTED = re.compile(
    r"(?:통계표?|자료|데이터|현황)\s*(?:을|를|만)?\s*(?:좀|더|다시)?\s*"
    r"(?:(?P<find>찾|검색|조회)[가-힣\s]*|(?:알려|보여)[가-힣\s]*)?[?.!~]*\s*$"
)
# 앞 답을 가리키거나 꾸미기만 하는 말: '다른 통계 찾아줘' · '방금 본 자료 보여줘'
POINTING_WORD = re.compile(
    r"^(?:방금|아까|직전|이전|지금|해당|관련|비슷|유사|다른|같은|나머지|최신|세부|상세|원본"
    r"|정확|자세|공식|많|적은|높|낮|연도|단위)"
)


def wants_other_statistics(question: str) -> bool:
    """볼 통계를 스스로 말하고 찾아 달라는 질문인가 ('국적 취득한 외국인 통계 찾아줘').
    사전에 없는 통계라 지표를 말하지 않은 것으로 읽히면 앞 질문의 지표로 답하게 된다"""
    wanted = STATS_WANTED.search(question)
    if not wanted or says_context(question):
        return False
    return len(_unknown_subjects(question[: wanted.start()])) >= (1 if wanted["find"] else 2)


def _unknown_subjects(said: str) -> list[str]:
    """볼 통계를 가리키는 낱말 가운데 사전 지표의 이름이 아닌 것"""
    compact = "".join(said.split())
    known = [compact[start:end] for start, end, _ in indicators.find_in_text(said)]
    words = [dynamic_indicator.JOSA_TAIL.sub("", w) for w in re.findall(r"[가-힣]+", said)]
    return [
        w
        for w in words
        if len(w) >= 2
        and w not in dynamic_indicator.GENERIC_WORDS
        and not POINTING_WORD.match(w)
        and not any(w in name or name in w for name in known)
        and _is_subject(w)
    ]


COUNT_ASKED = re.compile(
    r"(?:인구|수|건수|비율|비중|[가-힣]율|[가-힣]률)(?:은|는|이|가)?\s*(?:[?.!~]|$)"
)


ASK_VERB = re.compile(r"^(?:알려|보여|찾아|궁금|말해|구해|계산|비교)")


def asked_by_name(question: str, parsed: dict) -> dict:
    """값을 못 낸 질문을 사전 지표로 읽었지만 그 지표가 담지 못한 말이 있으면('통학 인구' → 총인구)
    지표를 질문에서 말한 이름으로 바꾼 조건: 이어 묻기('서울은?')가 사전 지표로 답하지 않게 한다"""
    if parsed.get("grounded") is not False or not indicators.spec(parsed.get("indicator") or ""):
        return parsed
    words = [w.strip("?.!~,") for w in question.split()]
    words = [
        w
        for w in words
        if w
        and not has_period(w)
        and not indicators.find_regions(w)
        and not ASKING_WORD.match(w)
        and not ASK_VERB.match(w)
        and not SEX_WORDS.search(w)
    ]
    name = re.sub(r"(?:은|는)$", "", " ".join(words))
    kept = {k: v for k, v in parsed.items() if k not in PREV_ROUTE}
    return {**kept, "indicator": "", "term": name} if name else parsed


def names_other_statistics(question: str, conditions: dict) -> bool:
    """앞 답의 지표에 없는 통계를 세는 말이나 기간과 함께 말했나
    ('통근 인구' 뒤의 '2025년 통학 인구'): 바꿀 조건을 되물을 말이 아니라 새 질문이다"""
    if says_context(question) or not (COUNT_ASKED.search(question) or has_period(question)):
        return False
    now = "".join(str(conditions.get(k) or "") for k in ("indicator", "term")).replace(" ", "")
    return any(w not in now for w in _unknown_subjects(question))


CONTEXT_WORDS = re.compile(r"같이|추가|빼|빼고|제외|대신|그대로|거기|거기에|보다|도\s")
# 도 이름의 '도'는 조사 '도'(서울도 보여줘)가 아니다: '경기도 시군별 …'이 앞 답에 더하는 말로 읽혔다
PROVINCE_DO = re.compile(r"(경기|강원|충청[남북]|전라[남북]|경상[남북]|제주)(?:특별자치)?도")


def says_context(question: str) -> bool:
    """앞 답에 더하거나 빼는 말('같이' · '빼고' · '서울도')이 있다"""
    return bool(CONTEXT_WORDS.search(PROVINCE_DO.sub(r"\1", question)))


def complete_question(question: str) -> bool:
    if says_context(question):
        return False
    return bool(
        indicators.find_in_text(question)
        and has_period(question)
        and ("전국" in question or indicators.find_regions(question))
    )


def region_list_question(question: str) -> bool:
    """지표와 지역 단위 목록('구별' · '시도별' · '25개 구 중')을 함께 말한 질문은 연도가 없어도
    새 질문이다. 질문이 답의 모양(목록)을 스스로 정해 앞 질문의 모양을 이어받을 것이 없다.
    조건 바꾸기 길로 가면 보정(목록 범위 sido · 지역 단위)을 거치지 않고, _retype 이 지역 하나를
    보고 목록을 한 지역 값으로 바꾼다 (12/03 '전국 시군구별 인구 분포' 뒤 '서울시 구별 인구 분포'
    → 서울 합계 한 값)"""
    if says_context(question):
        return False
    return bool(qa.patterns.BY_REGION.search(question) and indicators.find_in_text(question))


def inherit(
    parsed: dict,
    sources: dict,
    prev: dict,
    prev_sources: dict,
    question: str = "",
    said_alone: str = "",
    subject: str = "",
) -> tuple[dict, dict]:
    """said_alone: 직전 지역 · 기간을 붙이기 전 사용자가 한 말 ('혼인도 알려줘').
    붙인 질문('2025년 서울 혼인도 알려줘')에서는 낱말 하나만 말했는지 알 수 없어 이 말로 본다.
    subject: 지표마다 나눠 묻는 말의 지표. 사전에 없는 이름이어도 그 지표를 물은 말이라 앞 지표를
    이어받지 않는다"""
    p, s = copy.deepcopy(parsed), dict(sources)
    kind = p.get("type")
    if kind in NO_CONDITIONS or prev.get("type") in NO_CONDITIONS:
        return p, s
    alone = said_alone or question
    word = said_other_subject(alone, p.get("regions")) if alone else None
    if word and not names_indicator(question, p):
        # 앞 지표 대신 말한 낱말로: 지표가 없으면 계산 단계가 그 낱말로 표를 찾는다
        if not p.get("indicator") and not p.get("term"):
            p["term"] = word
        flow.add("지표 이어받기", "안 함", "질문이 " + josa(f"'{word}'", "을를") + " 물음")
    elif question and prev.get("indicator") and not subject and not names_indicator(question, p):
        keys = [
            "indicator",
            "term",
            "ages",
            "age_group",
            "age_note",
            "by",
            "dynamic_spec",
            "birth_ratio_base",
        ]
        if said_ages := qa.extract_ages(question):
            keys = [k for k in keys if k not in ("term", "ages", "age_group", "age_note")]
            p["ages"] = said_ages
            p.pop("age_group", None)
            p["term"] = prev["indicator"]
        for key in keys:
            if prev.get(key) is not None:
                p[key] = copy.deepcopy(prev[key])
        p.pop("unsupported", None)
        if "grounded" in prev:
            p["grounded"] = prev["grounded"]
        s["indicator"] = "inherited"
    # '요즘 · 최근 · 지금' 같은 말로 시점을 말했다(최근 값). 연도 숫자가 없어 기간 출처가
    # 기본값이어도 말한 시점이다: 앞 질문의 보는 방식 · 기간(추이 2021~2025)을 이어받지 않는다
    # asked.latest 는 연도를 말하지 않은 값 질문에도 붙는다: 시점 말을 문장에서 직접 본다
    said_latest = bool(question and LATEST_WORD.search(question))
    if (
        question
        and kind == "value"
        and prev.get("type") in ("trend", "compare", "rank")
        and s.get("regions") == "default"
        and s.get("period") == "default"
        and not said_latest
        and not VIEW_ASK.search(question)
        and names_indicator(question, parsed)
    ):
        for key in KEEP_VIEW:
            p[key] = copy.deepcopy(prev.get(key))
        kind = p.get("type")
        if prev_sources.get("period") in ("user", "inherited"):
            s["period"] = "inherited"
    if (
        prev.get("pairs")
        and kind in qa.PAIR_KINDS
        and s.get("regions") == "default"
        and s.get("period") == "default"
    ):
        # 묶음마다 지역과 연도가 달랐다 (2020년 서울 · 2025년 부산): 지역 · 기간을 따로 이어받으면
        # 한 기간의 지역 비교가 된다. 지역도 기간도 말하지 않은 값 질문이면 묶음째 이어받는다.
        # 순위 · 추이를 물었으면 묶음은 맞지 않는다
        p["pairs"] = copy.deepcopy(prev["pairs"])
        p["regions"] = [pair[0] for pair in prev["pairs"]]
        p["year"], p["start_year"], p["end_year"] = prev.get("year"), None, None
        p["type"] = kind = "value"
        s["regions"] = s["period"] = "inherited"
    if s.get("regions") == "default" and kind != "rank" and prev.get("regions"):
        p["regions"] = list(prev["regions"])
        s["regions"] = "inherited"
    if kind == "rank" and question and p.get("level") == "시군구" and not said_region(question):
        p["sido"] = prev.get("sido") or sido_of(prev.get("regions") or [])
        if p["sido"]:
            s["regions"] = "inherited"
    if p.get("type") == "value" and s.get("regions") == "inherited" and len(p["regions"]) > 1:
        if p.get("aggregate") != "sum" and not p.get("pairs"):
            p["type"] = kind = "compare"
    if (
        s.get("period") == "default"
        and not said_latest
        and prev_sources.get("period") in ("user", "inherited")
    ):
        if (
            kind == "rank"
            and prev.get("year")
            and not (prev.get("start_year") or prev.get("end_year") or prev.get("pairs"))
            and region_list_question(question)
        ):
            # 지역별 목록으로 바꿔도 앞에서 지정한 한 해를 유지한다.
            p["year"], p["start_year"], p["end_year"] = prev["year"], None, None
            if (p.get("asked") or {}).get("latest"):
                p["asked"] = {**p["asked"], "latest": False}
            s["period"] = "inherited"
        elif kind == prev.get("type"):
            for key in ("year", "start_year", "end_year"):
                p[key] = prev.get(key)
            s["period"] = "inherited"
    if question:
        survey_question = question
        if (
            not qa.survey_said(question)
            and not qa.REGISTERED_POPULATION.search(question)
            and s.get("indicator") == "inherited"
        ):
            previous = prev.get("asked") or {}
            if survey := previous.get("survey") or previous.get("survey_missing"):
                survey_question = f"{survey} 기준 {question}"
            elif previous.get("registered_population"):
                survey_question = f"주민등록인구 기준 {question}"
        qa.set_survey(survey_question, p)
    return p, s


def survey_switch(question: str, conditions: dict) -> dict | None:
    if not qa.survey_said(question) or not conditions.get("indicator"):
        return None
    rest = qa.without_survey(question)
    if indicators.find_in_text(rest) or said_region(rest):
        return None
    switched = qa.set_survey(question, copy.deepcopy(conditions))
    asked = switched.get("asked") or {}
    for measure in (switched.get("measure_conditions") or {}).values():
        qa.set_survey(question, measure)
    return switched if asked.get("survey") or asked.get("survey_missing") else None


def said_region(question: str) -> bool:
    return bool("전국" in question or indicators.find_regions(question))


def sido_of(regions: list[str]) -> str | None:
    if len(regions) != 1:
        return None
    found = indicators.resolve_region(regions[0])
    return regions[0] if found.get("status") == "ok" and found.get("kind") == "시도" else None


# 변경 추출이 단위(level)를 프롬프트의 두 값 대신 질문의 말로 적을 때가 있다 ('구별' → "구")
LEVEL_WORDS = {
    "시도": "시도",
    "시군구": "시군구",
    "시군": "시군구",
    "구군": "시군구",
    "자치구": "시군구",
    "시": "시군구",
    "군": "시군구",
    "구": "시군구",
}


def unit_scope_changes(changes: dict, conditions: dict, question: str = "") -> dict:
    """변경 추출이 낸 단위(level)를 표준 값으로 읽고, 시도 한 곳과 시군구 단위를 함께 말한
    변경('서울 구별로')은 그 시도 안의 시군구 순위로 바꾼다. 단위를 모르는 값이라며 버리면 지역만
    그 시도 한 곳으로 바뀌어 값 하나로 답한다 (순위 뒤 '서울 구별 인구분포' → 서울 전체 인구).
    시 한 곳이면 그 시 안의 구 목록(within)으로. 변경 추출이 단위만 적고 지역을 빠뜨렸으면 질문이
    말한 지역으로 본다. 지역을 더하거나 뺀 변경 · 범위를 이미 적은 변경은 단위만 표준 값으로
    고친다. 변경 추출이 순위가 아닌 유형(추이 · 값 · 비교)을 적었을 때도 단위만 고친다: 범위
    (sido · within)는 순위만 읽어, 지역을 범위로 옮기면 그 시도 조건이 빠지고 전국으로 답한다
    ('서울 구별 출생아 수 추이' → 전국 추이)"""
    level = changes.get("level")
    std = LEVEL_WORDS.get(level.strip().removesuffix("별")) if isinstance(level, str) else None
    if std is None:
        return changes
    out = {**changes, "level": std}
    region = out.get("regions")
    if std != "시군구" or out.get("sido") or out.get("within"):
        return out
    if out.get("type") not in (None, "rank"):
        return out
    if region is None:
        names = indicators.find_regions(question) if question else []
    elif isinstance(region, dict) and region.get("op") not in ("add", "remove"):
        names = _names(region.get("value"))
    else:
        return out
    if len(names) != 1:
        return out
    place = indicators.resolve_region(names[0])
    if place.get("status") != "ok":
        return out
    if place.get("kind") == "시도":
        scope = {"sido": names[0], "within": None}
    elif indicators.districts(place):
        scope = {"within": place["display"], "sido": None}
    else:
        return out
    out.pop("regions", None)
    if current := list(conditions.get("regions") or []):
        out["regions"] = {"op": "remove", "value": current}
    out.setdefault("type", "rank")
    return {**out, **scope}


def without_inherited(parsed: dict, original: dict, sources: dict):
    keys = [k for k in ("period", "regions") if sources.get(k) == "inherited"]
    tries = [(k,) for k in keys] + ([tuple(keys)] if len(keys) == 2 else [])
    for dropped in tries:
        p, source = copy.deepcopy(parsed), dict(sources)
        if "period" in dropped:
            for key in ("year", "start_year", "end_year"):
                p[key] = original.get(key)
        if "regions" in dropped:
            p["regions"] = list(original.get("regions") or [])
        source.update({key: "default" for key in dropped})
        yield p, source, dropped


def table_choice_options(found: dict) -> list[str]:
    clarify = found.get("clarify") or {}
    options = [str(o) for a in clarify.get("axes", []) for o in a.get("options", [])]
    options.extend(str(f["tbl_nm"]) for f in clarify.get("families", []) if f.get("tbl_nm"))
    return options


CHOICE_SPACE = re.compile(r"[\s,/·.?!]+")
CHOICE_YEAR = re.compile(r"(?:19|20)\d{2}(?:~(?:19|20)\d{2})?(?:년도?)?판?")
CHOICE_TAIL = re.compile(
    r"(?:년도|년|판|부터|까지|에서|사이|해줘|해주세요|괜찮아|이요|어|아|요|으로|로|만)*"
)
SEX_CHOICE = {"남": ("남자", "남성"), "여": ("여자", "여성")}


def is_choice_reply(question: str, options: list[str]) -> bool:
    """통계표 되묻기에 고른 답인가: 선택지 · 연도 · '아무거나'를 빼면 남는 말이 없다"""
    if not options:
        return False
    said = CHOICE_SPACE.sub("", question)
    if re.fullmatch(r"[1-9](?:번)?(?:이요|요)?", said):
        return True
    words = {
        CHOICE_SPACE.sub("", w) for o in options for w in (o, *o.split("·"), *SEX_CHOICE.get(o, ()))
    }
    rest = dialog.ANYTHING.sub(" ", said)
    for word in sorted(filter(None, words), key=len, reverse=True):
        rest = rest.replace(word, " ")
    rest = CHOICE_YEAR.sub(" ", timeref.RECENT_N_YEARS.sub(" ", rest))
    return rest != said and all(CHOICE_TAIL.fullmatch(part) for part in rest.split())


def pending_of(result: dict, question: str) -> dict | None:
    status = result.get("status")
    if status == "missing_year":
        return {"missing": "year", "original_question": question}
    if status == "ambiguous_region" and result.get("candidates"):
        return {
            "missing": "region",
            "region": result.get("region"),
            "options": list(result["candidates"]),
            "original_question": question,
        }
    return None


ALTERNATIVE_REPLY_MAX = 40
AGREE = re.compile(r"^\s*(응|네|예|그래|좋아|그걸로|그거로|그것으로|그거)\b")
REPLY_TAIL = re.compile(r"(이랑|랑|하고|까지|으로요|로요|으로|로|이요|요|도|만|을|를|은|는|이|가)$")


def alternative_by_words(reply: str, answers: list[dict]) -> str | None:
    if len(reply.strip()) > ALTERNATIVE_REPLY_MAX or not answers:
        return None
    if len(answers) == 1 and AGREE.match(reply):
        return "0"
    words = [REPLY_TAIL.sub("", w) for w in re.findall(r"[가-힣]{2,}", reply)]
    words = [w for w in words if len(w) >= 2 and w not in {"포함", "포함해서", "기준"}]

    def text(a: dict) -> str:
        notes = " ".join(map(str, ((a.get("result") or {}).get("notes") or [])))
        return f"{a.get('answer') or ''} {notes}"

    hits = [i for i, a in enumerate(answers) if words and any(w in text(a) for w in words)]
    return str(hits[0]) if len(hits) == 1 else None


def pick_region(reply: str, options: list[str]) -> str | None:
    reply = reply.strip()
    if len(reply) > REPLY_MAX_CHARS:
        return None
    if m := re.match(r"\s*([1-9])\s*번?", reply):
        index = int(m.group(1)) - 1
        return options[index] if index < len(options) else None
    said = re.sub(r"(이요|요|으로|로|입니다|이에요|예요)\s*[.!]?$", "", reply).replace(" ", "")
    if not said:
        return None
    exact = [o for o in options if o.replace(" ", "") == said]
    partial = [o for o in options if said in o.replace(" ", "")]
    for found in (exact, partial):
        if len(found) == 1:
            return found[0]
    return None


def replace_region(conditions: dict, asked: str | None, picked: str) -> dict:
    c = copy.deepcopy(conditions)
    regions = list(c.get("regions") or [])
    if asked in regions:
        regions[regions.index(asked)] = picked
    else:
        regions = [picked]
    c["regions"] = regions
    return c


def chart_request(question: str) -> str | None:
    """직전 답의 그림만 바꾸는 말이면 모양 (table · bar · line · pie · scatter · chart),
    아니면 None.
    차트 말을 지운 나머지에 요청 말 · 조사만 남아야 한다. 연도 · 지표 · 지역 · 성별 · 순위 같은
    조건이 남으면 조건 변경이라 변경 추출에 맡긴다 ('남자만 막대그래프로'를 전체 값의 막대로만
    바꿨다)"""
    q = question.strip()
    if len(q) > CHART_MAX_CHARS or not (view := chart_shape(q)):
        return None
    rest = q
    for pattern in [*CHART_WORDS.values(), CHART_NOUN]:
        rest = pattern.sub(" ", rest)
    return view if CHART_ONLY_REST.fullmatch(rest) else None


def chart_shape(question: str) -> str | None:
    """말한 차트 모양. 조건 변경과 함께 말해도 읽는다 ('남자만 막대그래프로' → bar)"""
    if not CHART_REQUEST.search(question):
        return None
    asked = CHART_INSTEAD.split(question)[-1]  # '표 말고 그래프로' → '그래프로'
    return next((view for view, pattern in CHART_WORDS.items() if pattern.search(asked)), None)


# 차트 말을 지운 뒤 홀로 남은 조사 · 모양 말 ('막대로' → '로')
CHART_LEFTOVER = re.compile(
    r"(?<!\S)(?:(?:형태|모양)\s*)?(?:으로|로)(?:는|도)?(?!\S)|(?<!\S)(?:형태|모양|말고|대신)(?!\S)"
)


def condition_part(question: str) -> str:
    """차트 말을 뺀 조건 부분 ('10개만 막대로 보여줘' → '10개만 보여줘')"""
    rest = question
    for pattern in [*CHART_WORDS.values(), CHART_NOUN]:
        rest = pattern.sub(" ", rest)
    return " ".join(CHART_LEFTOVER.sub(" ", rest).split())


COMPOSITION_REQUEST = re.compile(r"구성비|구성\s*으로|비중\s*으로")


def composition_request(question: str) -> bool:
    q = question.strip()
    return (
        len(q) <= REPLY_MAX_CHARS
        and bool(COMPOSITION_REQUEST.search(q) and CHART_REQUEST.search(q))
        and not ask_followup.has_explicit_year(q)
        and not indicators.find_in_text(q)
    )


SEX_VIEW_WORDS = re.compile(
    r"남녀\s*별?|(?<![구특])성별|나눠서?|나누어서?|나눈|구분해서?|따로|비교(?:해서?)?|각각|알려"
)


def only_sex_view_words(question: str) -> bool:
    """남녀로 나눠 보자는 말과 그림 말뿐인가. 다른 조건이 있으면 변경 추출에 맡긴다"""
    if not qa.SEX_SPLIT.search(question) or len(question) > CHART_MAX_CHARS:
        return False
    rest = SEX_VIEW_WORDS.sub(" ", question)
    for pattern in [*CHART_WORDS.values(), CHART_NOUN]:
        rest = pattern.sub(" ", rest)
    return bool(CHART_ONLY_REST.fullmatch(rest))


def only_splits_by_sex(question: str, state: dict) -> bool:
    """직전 답을 남녀로 나누라는 말뿐인가 ('남녀로 나눠줘' · '남녀 묶음 막대로').
    이미 나눈 답이면 아니다: 그림만 바꾸면 된다"""
    chart = (state.get("last") or {}).get("chart") or {}
    if chart.get("type") in ("group", "pyramid") or state["conditions"].get("split_sex"):
        return False
    return only_sex_view_words(question)


def region_sex_changes(question: str, conditions: dict) -> dict | None:
    """직전 지표를 지역별 · 남녀로 함께 나누라는 말의 지역 변경 ('시도별로 남녀 비교해줘')"""
    if not (by_region := REGION_SPLIT.search(question)):
        return None
    if not only_sex_view_words(REGION_SPLIT.sub(" ", question)):
        return None
    return region_split_changes(by_region[0], conditions)


def sex_split_question(question: str, state: dict) -> str | None:
    """남녀로 나눌 자료가 사전 표에 없는 지표면 앞 조건을 붙인 온전한 질문
    ('2025년 시도별 남녀 사망자 수 순위'). 성별 구분이 있는 다른 표는 새 질문 경로가 찾는다"""
    c = state["conditions"]
    if sex_view_changes(question, state):
        return None
    if by_region := region_sex_changes(question, c):
        c, _ = apply_changes(c, by_region)
    elif not only_splits_by_sex(question, state):
        return None
    name = c.get("term") or c.get("indicator")
    if not name or c.get("indicators") or c.get("type") not in qa.computing.SEX_SPLIT_KINDS:
        return None
    if indicators.canonical_name(c.get("indicator") or "") in qa.computing.NO_SEX_SPLIT:
        return None
    asked = {**c, "term": f"남녀 {name}", "indicator": f"남녀 {name}", "sex": "계"}
    if c["type"] == "rank":
        return rank_question(asked)
    return f"{inherited_question(asked)}{' 추이' if c['type'] == 'trend' else ''}"


def sex_view_changes(question: str, state: dict) -> dict | None:
    """직전 답을 남녀로 나눠 보자는 말의 조건 변경 ('남녀로 나눠줘' · '남녀 묶음 막대로' ·
    '인구 피라미드로'). 이미 그렇게 나눈 답이면 None: 그림만 바꾸면 된다"""
    q, conditions = question.strip(), state["conditions"]
    chart = (state.get("last") or {}).get("chart") or {}
    if qa.patterns.PYRAMID.search(q):
        if chart.get("type") == "pyramid" or chart_request(q) != "pyramid":
            return None
        if indicators.canonical_name(conditions.get("indicator") or "") != "총인구":
            return None
        changes: dict[str, Any] = {"type": "composition", "by": qa.patterns.AGE_SEX}
        if not conditions.get("regions"):
            changes["regions"] = {"op": "set", "value": [conditions.get("sido") or "전국"]}
        return changes
    if by_region := region_sex_changes(q, conditions):
        listed, _ = apply_changes(conditions, by_region)
        splits = qa.computing._splits_by_sex({**listed, "sex": "계"})
        return {**by_region, "split_sex": True} if splits else None
    if not only_splits_by_sex(q, state):
        return None
    if conditions.get("type") == "composition" and conditions.get("by") in (None, "age"):
        # 연령대로 나눈 인구를 남녀로도 나눈다
        people = indicators.canonical_name(conditions.get("indicator") or "") == "총인구"
        return {"type": "composition", "by": qa.patterns.AGE_SEX} if people else None
    # 남자만 본 뒤의 '남녀로 나눠줘'도 나눈다
    splits = dynamic_indicator.survey_by_sex(
        conditions.get("dynamic_spec")
    ) or qa.computing._splits_by_sex({**conditions, "sex": "계"})
    return {"split_sex": True} if splits else None


BY_GU = re.compile(r"(시군구|구|군)\s*(별|마다)")
BY_SIDO = re.compile(r"(시도|지역)\s*(별|마다)")
REGION_SPLIT = re.compile(r"(?<![가-힣])(?:시군구|구|군|시도|지역)\s*(?:별|마다)(?:로)?")
REGION_SPLIT_ONLY = re.compile(
    r"(?:시군구|구|군|시도|지역)\s*(?:별|마다)(?:로)?\s*"
    r"(?:(?:더\s*)?(?:자세히|자세하게|상세히|상세하게|구체적으로)\s*)?"
    r"(?:(?:보여|알려)\s*(?:줘요?|주세요|줄래요?)?)?\s*[?.!~]*"
)


def region_split_changes(question: str, conditions: dict) -> dict | None:
    q = question.strip()
    if (
        not REGION_SPLIT_ONLY.fullmatch(q)
        or len(q) > REPLY_MAX_CHARS
        or indicators.find_in_text(q)
        or ask_followup.has_explicit_year(q)
        or said_region(q)
    ):
        return None
    regions = list(conditions.get("regions") or [])
    changes: dict[str, Any] = {"type": "rank"}
    if regions:
        changes["regions"] = {"op": "remove", "value": regions}
    if BY_GU.search(q):
        sido = conditions.get("sido") or sido_of(regions)
        return {**changes, "level": "시군구", "sido": sido} if sido else None
    if BY_SIDO.search(q):
        return {**changes, "level": "시도", "sido": None}
    return None


FOLLOW_LEAD = r"(?:그럼|그러면|그렇다면|그리고|혹시)?\s*"
REGION_ONLY_REST = re.compile(
    rf"\s*{FOLLOW_LEAD}"
    r"(?:이랑|[\s,·와과랑하고및])*(?:광역시|특별시|특별자치시|특별자치도|시|도|군|구)?\s*"
    r"(?:의\s*경우(?:에)?|쪽|에서|에선)?\s*(?:은|는|도|이면|면)?\s*요?\s*"
    r"(?:어때요?|어떤가요?|어떤데요?|어떻게\s*(?:돼요?|되나요?|돼\?))?\s*[?.!~]*\s*"
)
# 순위 뒤 '경기도 안에서는?': 그 시도 안의 시군구 순위로
IN_SIDO_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?P<place>[가-힣]+?)\s*(?:안에서|안에선|내에서|내에선|안|내)\s*"
    r"(?:만|는|은|도)?\s*(?:순위|순위는|순위로)?\s*(?:어때요?|보여\s*줘요?|알려\s*줘요?)?\s*[?.!~]*\s*"
)
# 순위 뒤 '낮은 순으로' · '많은 순서로' · '오름차순'
ORDER_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?:(?P<low>낮은|적은|작은)\s*(?:순|순서|쪽)|(?P<high>높은|많은|큰)\s*(?:순|순서|쪽)"
    r"|(?P<asc>오름차순|꼴찌부터)|(?P<desc>내림차순))\s*(?:부터|으로|로)?\s*(?:정렬)?\s*"
    r"(?:해|보여|바꿔)?\s*(?:줘요?|주세요)?\s*[?.!~]*\s*"
)
# 추이 뒤 '10년으로 늘려줘' · '기간을 3년으로': 기간 길이만 바꿈
SPAN_TO = re.compile(
    r"(?<![\d.])(\d{1,2})\s*년\s*(?:치|간|동안)?\s*(?:으로|로)(?=\s|$|[?.!~]|는|도|만)"
    r"(?!\s*(?:나눠|나누|나눈|묶어|묶은|끊어|단위))"
)
# 'N년으로'만으로는 기간 길이인지 줄여 말한 연도인지 모른다: '24년으로 바꿔줘'는 2024년이다.
# 기간을 말하는 낱말이 함께 있을 때만 길이로 본다 (나머지는 변경 추출이 읽는다)
PERIOD_CUE = re.compile(r"늘려|늘리|줄여|줄이|기간|최근|동안|\d\s*년\s*(?:치|간)")
PERIOD_LENGTH_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?:기간을?\s*)?(?:최근\s*)?\d{{1,2}}\s*년\s*(?:치|간|동안)?\s*(?:으로|로)?\s*"
    r"(?:만|은|는|도)?\s*(?:늘려|줄여|바꿔|보여|해|봐)?\s*(?:줘요?|주세요|줄래요?|봐요?)?\s*[?.!~]*\s*"
)
ALSO = re.compile(rf"^\s*{FOLLOW_LEAD}도\s*요?\s*(?:어때요?)?\s*[?.!~]*\s*$")


def only_regions(question: str) -> tuple[list[str], str] | None:
    q = question.strip()
    if len(q) > REPLY_MAX_CHARS:
        return None
    if indicators.find_in_text(q) or ask_followup.has_explicit_year(q):
        return None
    regions = indicators.find_regions(q)
    if not regions:
        return None
    rest = q
    for name in sorted(regions, key=len, reverse=True):
        rest = rest.replace(name, " ")
    if not REGION_ONLY_REST.fullmatch(rest):
        return None
    return regions, rest


def _several_places(regions: list[str], rest: str) -> bool:
    return len(regions) > 1 and bool(re.search(r"랑|와|과|하고|및|,|·", rest))


def region_only_changes(question: str, conditions: dict) -> dict | None:
    if conditions.get("type") in ("rank", None):
        return None
    if not (found := only_regions(question)):
        return None
    regions, rest = found
    if len(regions) > 1 and not _several_places(regions, rest):
        return None
    return {"regions": {"op": "add" if ALSO.match(rest) else "set", "value": regions}}


SEX_REPLY = re.compile(
    r"(?:그럼|그러면|그리고)?\s*(?P<sex>[남여])(?:자|성)(?:들)?(?:만|은|는)?\s*"
    r"(?:(?:보여|알려)\s*줘요?|어때요?)?\s*[?.!~]*"
)


def sex_only_changes(question: str, conditions: dict) -> dict | None:
    """성별만 바꾸자는 말이면 그 변경 ('여자는?')"""
    said = SEX_REPLY.fullmatch(question.strip())
    return {"sex": said["sex"]} if said and conditions.get("type") else None


def rank_scope_changes(question: str, conditions: dict) -> dict | None:
    """순위 뒤 '경기도 안에서는?': 그 시도 안의 시군구 순위로. 범위가 있는 목록 뒤에 지역만
    말하면('경기도 시군별 …' → '부산은?', '수원시 구별 …' → '성남시는?') 목록의 범위를
    그 지역으로"""
    if conditions.get("type") != "rank":
        return None
    if said := IN_SIDO_REPLY.fullmatch(question):
        regions = indicators.find_regions(said["place"])
    elif (conditions.get("sido") or conditions.get("within")) and (found := only_regions(question)):
        regions = found[0]
    else:
        return None
    if len(regions) != 1:
        return None
    place = indicators.resolve_region(regions[0])
    if place.get("status") != "ok":
        return None
    if place.get("kind") == "시도":
        # 시 안의 구 목록에서 왔으면 그 범위를 지운다
        cleared = {"within": None} if conditions.get("within") else {}
        return {"sido": regions[0], "level": "시군구", **cleared}
    if conditions.get("within") and indicators.districts(place):
        return {"within": place["display"], "sido": None}
    return None


# 연령 말을 지운 뒤 남아도 되는 말 ('65세 이상 여자만' → ' 여자만', '노인은?' → ' 은?')
AGE_ONLY_REST = re.compile(
    rf"\s*{FOLLOW_LEAD}(?P<sex>남자|여자|남성|여성)?\s*(?:인구|사람|층)?\s*"
    r"(?:만|은|는|(?P<also>도)|의|으로|로)?\s*(?:만)?\s*(?P<together>같이|함께)?\s*"
    r"(?:(?:보여|알려|바꿔|해)\s*(?:줘요?|주세요|줄래요?)?|어때요?|어떤가요|보면요?|본다면)?"
    r"\s*[?.!~]*\s*"
)


def _without_ages(text: str) -> str:
    text = agegroup.native_to_digits(text)
    spans = [(a, b) for a, b, _ in qa.age_spans(text)]
    spans += [(a, b) for a, b, _ in agegroup.spans(text)]
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + " " + text[end:]
    return text


def age_only_changes(question: str, conditions: dict) -> dict | None:
    """'65세 이상만' · '노인은?' · '20대 여자만'처럼 연령(과 성별)만 바꾸는 후속 질문 → 바꿀 조건.
    변경 추출 형식에는 연령이 없어 HCX가 지표('고령인구')로 바꾸거나 새 질문으로 읽어 앞 조건을
    잃는다"""
    if not (conditions.get("indicator") or conditions.get("term")):
        return None
    q = condition_part(question) if chart_shape(question) else question.strip()
    if len(q) > REPLY_MAX_CHARS or not (bands := qa.resolved_ages(q)):
        return None
    if not (said := AGE_ONLY_REST.fullmatch(_without_ages(q))):
        return None
    kept = conditions.get("ages") or []
    if (said["also"] or said["together"]) and kept:
        # '40대도 같이': 앞 연령에 더한다 (바꾸면 앞 연령 값이 빠진다)
        bands = [list(b) for b in kept] + [b for b in bands if list(b) not in map(list, kept)]
    changes: dict = {"ages": bands}
    if said["sex"]:
        changes["sex"] = "남" if said["sex"] in ("남자", "남성") else "여"
    return changes


def sex_split_changes(question: str, changes: dict) -> dict | None:
    """'성별로 나눠서' · '남성 여성 각각은?': 변경 추출의 성별 칸은 계 · 남 · 여 하나뿐이라 둘 다를
    적지 못하고 한 성별(남)을 고른다. 첫 질문과 같은 말 규칙(SEX_SPLIT)으로 남 · 여 나눠 보기로"""
    if changes.get("indicator") or not SEX_SPLIT.search(question) or SEX_TOTAL.search(question):
        return None
    return {**{k: v for k, v in changes.items() if k != "sex"}, "split_sex": True}


def compare_region_changes(question: str, conditions: dict, changes: dict) -> dict | None:
    """'부산 평균이랑 견줘 줘': 비교로 바꾸면서 말한 지역을 변경 추출이 빠뜨렸다.
    말한 지역을 더한다"""
    if changes.get("type") != "compare" or changes.get("regions"):
        return None
    current = list(conditions.get("regions") or [])
    said = [
        name
        for name in indicators.find_regions(question)
        if indicators.resolve_region(name).get("status") == "ok"
        and not any(_same_region(name, r) for r in current)
    ]
    if not said:
        return None
    if not current:
        said = ["전국", *said]  # 지역을 말하지 않은 앞 질문은 전국: 비교에 남긴다
    return {**changes, "regions": {"op": "add", "value": said}}


def out_of_range_period(changes: dict, state: dict) -> dict:
    """범위 밖이라 답하지 못한 연도 뒤 '있는 데까지만': 변경 추출은 끝 연도(자료 마지막 해)만
    준다. 앞 연도(2060)를 시작으로 이어받으면 2025~2060 기간이 되니, 끝 연도 한 해로 본다"""
    if (
        (state.get("last") or {}).get("status") != "out_of_range"
        or state["conditions"].get("start_year")
        or changes.get("year")
        or changes.get("start_year")
        or not changes.get("end_year")
    ):
        return changes
    rest = {k: v for k, v in changes.items() if k != "end_year"}
    return {**rest, "year": changes["end_year"]}


# 순위 답 뒤 앞 답의 지역을 가리키는 말 ('거기 사망자는?' · '그 지역 혼인 건수는?' · '1위 지역은?').
# '11위' · '21위'의 끝자리 1위는 아니다
POINTED_REGION = re.compile(
    r"거기|그곳|그\s*(?:지역|시도|도시|곳|동네)"
    r"|(?<!\d)1\s*위(?:\s*(?:지역|시도|한\s*곳|인\s*곳))?"
)


def ranked_regions(result: dict) -> list[str]:
    """순위 답의 1위 지역 이름. 값이 같아 공동 1위면 그 지역 모두"""
    rows = [
        r
        for r in result.get("ranking") or []
        if isinstance(r.get("region"), str) and r.get("region")
    ]
    if not rows:
        return []
    rows.sort(key=lambda r: r.get("rank") if r.get("rank") is not None else 10**9)
    first = rows[0].get("rank")
    if first is None:
        return [rows[0]["region"]]
    return [r["region"] for r in rows if r.get("rank") == first]


def pointed_region_changes(question: str, state: dict, changes: dict) -> dict | None:
    """순위 답 뒤 '거기 사망자는?': '거기'는 앞 답의 1위 지역(공동 1위면 그 지역 모두)이다.
    변경 추출이 [직전 답]에서 지역을 찾아 적어야 하는데 자주 비워 두어, 순위 유형이 남아 새 지표의
    순위로 답했다. 코드가 1위 지역으로 바꾸고, 순위 유형만 값으로 바꾼다 (변경 추출이 추이 ·
    비교로 적었으면 그 유형과 기간은 그대로)"""
    if state["conditions"].get("type") != "rank" or not POINTED_REGION.search(question):
        return None
    if indicators.find_regions(POINTED_REGION.sub(" ", question)):
        return None  # 지역을 직접 말했다
    ranked = (state.get("last") or {}).get("ranked") or []
    if not ranked:
        return None
    dropped = ("regions", "type", "top", "ascending", "level", "sido", "within")
    rest = {k: v for k, v in changes.items() if k not in dropped}
    kind = changes.get("type")
    if kind not in TYPES or kind in ("value", "rank"):
        kind = "compare" if len(ranked) > 1 else "value"
    return {**rest, "regions": {"op": "set", "value": list(ranked)}, "type": kind}


# 기간만 자료 마지막 해로 바꾸는 말 ('그럼 가장 최근 값만 알려 줘' · '지금 기준으로')
LATEST_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?:(?:나와|나와\s*있는|있는)\s*)?(?:가장\s*|제일\s*)?"
    r"(?:최근|최신|지금|현재)\s*(?:값|자료|수치|것|거|걸|기준|연도)?\s*"
    r"(?:으로|로|만|은|는|이|가|을|를)?\s*(?:만)?\s*(?:으로|로)?\s*"
    r"(?:(?:보여|알려|해|바꿔)\s*(?:줘요?|주세요|줄래요?)?|어때요?)?\s*[?.!~]*\s*"
)


def latest_changes(question: str, conditions: dict) -> dict | None:
    """'그럼 가장 최근 값만 알려 줘': 기간만 자료 마지막 해로. 시간 읽기(timeref)는 '최근'만으로는
    기간을 정하지 않고, 변경 추출은 예측 · 범위 밖 답 뒤에 연도를 비우거나 새 질문으로 읽어
    같은 거절이 되풀이되거나 지역 · 지표를 잃었다"""
    if not (conditions.get("indicator") or conditions.get("term")):
        return None
    if not LATEST_REPLY.fullmatch(question.strip()):
        return None
    if conditions.get("type") == "trend" and re.search(r"값|수치", question):
        return {"latest": True, "type": "value"}  # 추이 뒤 '최근 값만': 한 해 값으로
    return {"latest": True}


# 연령 말을 지운 지표 이름에 남아도 되는 말 ('고령인구' → '', '어르신 인구' → ' 인구',
# '고령인구 비율' → ' 비율'). '사망자 수'처럼 다른 지표 말이 남으면 연령 지표가 아니다
AGE_ONLY_INDICATOR_REST = re.compile(r"\s*(?:인구|사람|층)?\s*(?:수|비율|비중)?\s*")


def age_indicator_changes(question: str, changes: dict) -> dict | None:
    """이어 묻기에서 '노인 몇 명인지도' · '거기 어르신은?': 변경 추출이 연령 말을 지표('고령인구')로
    적어 사전에 없는 지표로 표 안내가 되거나, 사람 수를 물었는데 비율 지표('고령인구 비율')로
    바꿨다. 첫 질문처럼 총인구 + 그 연령으로 본다"""
    name = (changes.get("indicator") or "").strip()
    if not name or not qa.resolved_ages(name) or not (bands := qa.resolved_ages(question)):
        return None
    if not AGE_ONLY_INDICATOR_REST.fullmatch(_without_ages(name)):
        return None  # 연령 말 밖에 지표가 있다 ('65세 이상 사망자 수'는 사망자 수)
    canonical = indicators.canonical_name(name)
    if canonical is not None and (
        dynamic_indicator.PCT_ASK.search(question) or "비율" not in canonical
    ):
        return None  # 사전 지표 그대로 ('노인 비율은?'은 고령인구 비율)
    return {**changes, "indicator": "총인구", "ages": bands}


def order_changes(question: str, conditions: dict) -> dict | None:
    """순위 뒤 '낮은 순으로': 순서만 바꾸고 개수 · 단위는 그대로"""
    if conditions.get("type") != "rank" or not (said := ORDER_REPLY.fullmatch(question)):
        return None
    return {"ascending": bool(said["low"] or said["asc"])}


def period_length_reply(question: str) -> bool:
    """'10년으로 늘려줘' · '기간을 3년으로'처럼 기간 길이만 말한 후속 질문"""
    return bool(PERIOD_LENGTH_REPLY.fullmatch(question) and recent_years(question))


# 값 · 추이 · 비교 뒤 '최근 5년간 추이를 보여줘' · '지난 10년 변화는?'
RECENT_TREND_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?:최근|지난)\s*\d{{1,2}}\s*년\s*(?:간|동안)?\s*(?:의\s*)?"
    r"(?:추이|추세|변화|흐름)?\s*(?:는|은|도|를|을|로|으로)?\s*"
    r"(?:어때요?|어떤가요|(?:보여|알려|해|봐)\s*(?:줘요?|주세요|줄래요?)?)?\s*[?.!~]*\s*"
)


def recent_trend_reply(question: str, conditions: dict) -> bool:
    """같은 조건의 최근 N년 추이만 물은 후속 질문. 변경 추출(HCX) 분류에 맡기면 실행마다 다르다.
    순위 · 구성비 뒤에는 무엇의 추이인지 정해야 해 변경 추출에 맡긴다"""
    return (
        conditions.get("type") in ("value", "trend", "compare")
        and bool(RECENT_TREND_REPLY.fullmatch(question))
        and bool(recent_years(question))
    )


def _ask_indicator(regions: list[str], rest: str) -> dict:
    several = _several_places(regions, rest)
    place = " · ".join(regions) if several else " ".join(regions)
    first = regions[0] if several else place
    reason = f"{place}의 어떤 통계를 볼지 알려 주세요."
    return {
        "status": "unclear",
        "answer": f"{reason}\n예) 2025년 {first} 인구 / 최근 5년 {first} 출생아 수 추이 / "
        f"{first} 고령인구 비율",
        "parsed": {},
        "result": {"status": "unclear", "reason": reason},
        "sources": [],
        "chart": None,
        "request_type": UNCLEAR,
        "trace": {},
        ASK_INDICATOR: ", ".join(regions) if several else place,
    }


def with_asked_place(question: str, place: str) -> str | None:
    if indicators.find_regions(question) or qa.NATIONWIDE.search(question):
        return None
    return f"{place} {question.strip()}"


AMONG = re.compile(r"^\s*(?:그\s*중에?서?|이\s*중에?서?|그\s*가운데|그\s*안에서|거기서|여기서)\s*")
GROUP_NOUN_BEFORE_RATIO = (
    r"(?:인구|사람들?|주민들?)\s*(?:[의은는이가]\s*)?"
    r"(?=비율|비중|(?:몇\s*)?(?:%|퍼센트|프로))"
)
GENERIC_GROUP_RATIO = re.compile(rf"^(?:남성|여성|남자|여자)?\s*{GROUP_NOUN_BEFORE_RATIO}")
# 질문이 분모를 스스로 말하는 것 ("전체 가구 중", "서울 인구 중"): 직전 대상 안의 비율이 아니다
OWN_BASE = re.compile(r"[가-힣]\s*(?:중에?서?|가운데)\s")


def _with_demographics(term: str, conditions: dict) -> str:
    if ages := conditions.get("ages"):
        said_ages = qa.resolved_ages(term)
        missing = [indicators.age_label(band) for band in ages if list(band) not in said_ages]
        term = " ".join([*missing, term]).strip()
    sex = conditions.get("sex")
    if gender := {"남": "남성", "여": "여성"}.get(sex):
        if not qa.GENDER_WORDS[sex].search(term):
            other = "남" if sex == "여" else "여"
            if dynamic_indicator.PCT_ASK.search(term):
                if qa.GENDER_WORDS[other].search(term):
                    return term
            else:
                term = _without_gender(term, other)
            term = f"{gender} {term}"
    return term


def ratio_followup(question: str, state: dict) -> str | None:
    c = state.get("conditions") or {}
    q = question.strip()
    if len(q) > REPLY_MAX_CHARS + 10 or not dynamic_indicator.PCT_ASK.search(q):
        return None
    if c.get("type") not in ("value", "compare", "trend"):
        return None
    rest = AMONG.sub("", q).strip()
    if OWN_BASE.search(rest):
        # "전체 가구 중 혼자 사는 집 비율은?": 분모를 질문이 말하므로 직전 대상(인구)을 붙이면
        # "총인구 중 전체 가구 중 … 비율"이 되어 분모를 잘못 읽는다. 변경 추출(HCX)에 맡긴다
        return None
    # "그중 65세 이상 비율"의 연령은 직전 집단을 나누는 조건이다.
    # 연령을 빼고도 지표 이름이 남으면 새 지표로 처리한다.
    indicator_text = q
    if rest != q:
        rest = qa.agegroup.native_to_digits(rest)
        indicator_text = dynamic_indicator._without_age_words(rest)
        if GENERIC_GROUP_RATIO.match(indicator_text):
            rest = " ".join(re.sub(GROUP_NOUN_BEFORE_RATIO, " ", rest, count=1).split())
            indicator_text = dynamic_indicator._without_age_words(rest)
    if names_indicator(indicator_text, {}):
        return None
    spec = c.get("dynamic_spec") or indicators.spec(c.get("indicator") or "") or {}
    if spec.get("unit") == "%" or spec.get("kind") in ("ratio", "composition"):
        return None
    term = str(c.get("term") or "")
    name = indicators.canonical_name(c.get("indicator") or "")
    if name and name not in {n for *_, n in indicators.find_in_text(term) or []}:
        # 직전 질문 이해가 적은 낱말(term)이 그 지표를 가리키지 않는다 ('작년' 같은 다른 말):
        # 그 말을 붙이면 "작년 중 비중은?"이 되어 무엇의 비율인지 사라진다. 지표 이름을 쓴다
        term = name
    term = re.sub(r"\s*수$", "", term or str(c.get("indicator") or "")).strip()
    if not term or not rest:
        return None
    term = _with_demographics(term, c)
    if (survey := (c.get("asked") or {}).get("survey")) and not qa.survey_said(q):
        if not qa.survey_said(term):
            term = f"{survey} 기준 {term}"
    where = ", ".join(c.get("regions") or []) or "전국"
    return " ".join(p for p in (period_text(c), where, f"{term} 중 {rest}") if p)


PEOPLE_WORDS = re.compile(r"사람|인구|주민")


def says_both_sexes(question: str) -> bool:
    return bool(qa.SEX_SPLIT.search(question)) and not qa.patterns.SEX_TOTAL.search(question)


def asks_new_view(question: str, changes: dict) -> bool:
    """지표 이름과 보는 방식('순위' · '추이' · '비교' …)을 함께 말한 이어 묻는 말인데 변경
    추출이 유형을 정하지 않았거나, 함께 말한 나누는 방식을 놓쳤다 ('시도별 남녀 인구 비교해줘'를
    남자 인구 하나로: 변경 추출에는 남녀를 나누는 칸이 없다)"""
    if not indicators.find_in_text(question):
        return False
    kind = (changes or {}).get("type")
    if kind is None and VIEW_ASK.search(question):
        return True
    by_region = qa.patterns.BY_REGION.search(question) and kind != "rank"
    return bool(by_region) or says_both_sexes(question)


def asks_other_people(question: str, conditions: dict) -> bool:
    q = qa.without_survey(question)
    if not PEOPLE_WORDS.search(q) or indicators.find_in_text(q):
        return False
    current = [str(conditions.get(k) or "") for k in ("indicator", "term")]
    if conditions.get("indicator") == "총인구":
        return False
    return not any(w and w.replace(" ", "") in q.replace(" ", "") for w in current)


def inherited_question(parsed: dict) -> str:
    where = ", ".join(parsed.get("regions") or [])
    what = parsed.get("term") or parsed.get("indicator") or ""
    for name in parsed.get("indicators") or [] if not what else []:
        # 지표마다 나눠 답한 질문: '강아지 키우는 집과 고양이 키우는 집'
        what = f"{qa._josa(what, '과와')} {name}" if what else name
    if (
        parsed.get("indicator") in qa.BIRTH_RATIO_OPPOSITE
        and (base := parsed.get("birth_ratio_base")) is not None
    ):
        what = qa.birth_ratio_label(parsed["indicator"], base)
    return " ".join(p for p in (period_text(parsed), where, _with_demographics(what, parsed)) if p)


def measure_questions(conditions: dict) -> list[tuple[str, str]]:
    """여러 지표의 답 → [(지표, 그 지표만 묻는 문장)]. 표에서 계산한 지표가 하나라도 있을 때만
    (사전 지표만이면 qa.compute 가 지표마다 계산한다).
    조건을 남기지 않은 지표는 답 전체의 조건으로 묻는다"""
    measures = conditions.get("measure_conditions") or {}
    names = conditions.get("indicators") or list(measures)
    if len(names) < 2 or not any(m.get("dynamic_spec") for m in measures.values()):
        return []
    clean = {"term": None, "indicators": None, "measure_conditions": None, "dynamic_spec": None}
    asks = []
    for name in names:
        measure = {**measures.get(name, conditions), **clean, "indicator": name}
        recent = (measure.get("asked") or {}).get("recent")
        if measure.get("type") == "trend" and recent and not measure.get("end_year"):
            # 자료의 마지막 해를 기준으로 각 표에서 기간을 정한다. 앞 답의 연도는 쓰지 않는다.
            text = inherited_question({**measure, "year": None})
            asks.append((name, f"최근 {recent}년 {text} 추이"))
        elif measure.get("type") == "rank":
            asks.append((name, rank_question(measure)))
        elif measure.get("type") == "composition":
            asks.append((name, f"{inherited_question(measure)} 구성비"))
        else:
            asks.append((name, inherited_question(measure)))
    return asks


def rank_question(m: dict) -> str:
    """순위로 물은 지표를 그 지표만 다시 묻는 말 ('2024년 시도별 출생아 수 상위 3곳').
    지역 목록이 아니라 단위 · 범위 · 순서가 질문의 모양이다"""
    scope = m.get("within") or m.get("sido") or ""
    order = "하위" if m.get("ascending") else "상위"
    tail = "낮은 순으로 순위" if m.get("ascending") else "순위"
    if top := m.get("top"):
        tail = f"{order} {top}곳"
    what = _with_demographics(m.get("term") or m.get("indicator") or "", m)
    level = f"{m.get('level') or '시도'}별"
    return " ".join(p for p in (period_text(m), scope, level, what, tail) if p)


def lost_measures(conditions: dict) -> list[str]:
    """지표마다 남긴 표 계산 중 qa.compute 가 함께 다시 하지 못하는 지표. 칸 여러 개를 더한 계산
    (parts_op)이나 바뀐 조건에 맞지 않는 계산은 사전 지표도 아니면 그 지표만 빠진 답이 된다"""
    return [
        name
        for name, m in (conditions.get("measure_conditions") or {}).items()
        if m.get("dynamic_spec")
        and not qa._dynamic_fits(m)
        and not indicators.spec(m.get("indicator") or "")
    ]


async def _measures_apart(question: str, asks: list, state: dict, user_id: int | None) -> dict:
    """지표마다 바뀐 조건으로 다시 찾아 계산한다. 한 문장으로 다시 찾으면 지표를 다시 나눠야
    하는데 그 나눔이 늘 같지 않다"""
    searched = " 그리고 ".join(asked for _, asked in asks)
    res, _, _ = await _separate_measures(searched, asks, state, user_id)
    res.update(question=question, search_question=searched)
    return res


def summary_request(question: str) -> bool:
    return len(question.strip()) <= REPLY_MAX_CHARS and bool(SUMMARY_REQUEST.search(question))


# '지금까지 분석한 내용을 요약해줘' · '다 정리해줘' · '전체 내용 요약해줘': 직전 답이 아니라
# 대화 전체. 범위를 가리키는 말(때 · 양 · 대화)이 요약 · 정리 앞에 온다. '다시'의 '다',
# '전체적으로'(대체로)는 범위가 아니다
WHOLE_TALK = re.compile(
    r"(?:지금까지|여태(?:까지)?|이때까지|이제까지|그동안|처음부터|앞에서|앞서|위에서"
    r"|전체(?!적)|전부|모두|(?<![가-힣])다(?![가-힣])|대화|물어본|나눈|본\s*(?:것|거|내용))"
    r".{0,15}?(?:요약|정리)"
)
HISTORY = 10


def whole_talk_summary_request(question: str, answered: list[dict] | None = None) -> bool:
    """대화 전체를 정리해 달라는 말. 지표 · 지역 · 연도를 말했으면 그 답이 이 대화에 있을 때만
    정리다 ('지금까지 물어본 서울 인구 정리해줘'). 없으면 새 통계를 묻는 말이다
    ('서울 전체 인구 정리해줘'). answered: 이 대화의 답 (next_state 의 answered)"""
    q = question.strip()
    if len(q) > CHART_MAX_CHARS or not WHOLE_TALK.search(q):
        return False
    scope = talk_scope(q)
    if not any(scope.values()) and not ask_followup.has_explicit_year(q):
        return True
    return talked_about(answered, scope)


def asks_new_numbers(question: str, answered: list[dict] | None = None) -> bool:
    """대화 보고서(report)로 고른 말이 새 통계를 묻는가: 지표 이름이나 연도를 말했는데 그 답이 이
    대화에 없다 ('서울 전체 인구 정리해줘'). 말한 범위의 답이 있으면 그 답들의 보고서다
    ('지금까지 물어본 서울 인구를 보고서로 정리해줘'). 지역만 말한 것은 보고서 범위다"""
    if not (indicators.find_in_text(question) or ask_followup.has_explicit_year(question)):
        return False
    return not talked_about(answered, talk_scope(question))


def talked_about(answered: list[dict] | None, scope: dict[str, set]) -> bool:
    """말한 범위의 답이 이 대화에 있나"""
    return any(in_scope(a.get("figure") or {}, scope) for a in answered or [])


def answered_entry(res: dict, line: str) -> dict | None:
    """대화 상태에 남길 답 하나: 정리 범위를 견줄 조건(지표 · 지역 · 기간)과 요약 줄"""
    fig = res.get("figure") or {}
    if not fig:
        return None
    cond = fig.get("conditions") or {}
    kept = {
        "indicator": fig.get("indicator"),
        "conditions": {"region": cond.get("region"), "period": cond.get("period")},
        "rows": [{"label": r.get("label")} for r in fig.get("rows") or []],
    }
    return {"line": line, "figure": kept}


def talk_scope(question: str) -> dict[str, set]:
    """정리 요청이 말한 범위 ('지금까지 물어본 서울 인구' → 지표 {총인구}, 지역 {서울특별시}).
    말하지 않은 것은 빈 집합 (그 조건으로는 거르지 않는다)"""
    regions = set()
    for name in indicators.find_regions(question):
        reg = indicators.resolve_region(name)
        if reg.get("status") != "ok":
            continue
        if reg.get("kind") == "전국":
            # '전체 내용 요약해줘'의 '전체'는 전국의 별칭으로 잡히지만 범위를 든 말이 아니다
            continue
        regions.add(reg.get("display") or name)
    if indicators.NATIONAL_WORDS.search(question):
        regions.add("전국")  # '전국 · 우리나라'는 지역 찾기에 잡히지 않는다
    return {
        "indicators": {name for *_, name in indicators.find_in_text(question) or []},
        "regions": regions,
        "years": {int(y) for y in timeref.BARE_YEAR.findall(question)},
    }


def scope_text(scope: dict[str, set]) -> str:
    years = [f"{y}년" for y in sorted(scope["years"])]
    return " ".join([*sorted(scope["regions"]), *years, *sorted(scope["indicators"])])


def in_scope(fig: dict, scope: dict[str, set]) -> bool:
    """답의 figure 가 정리 범위 안에 드는가. 말한 조건마다 모두 맞아야 한다"""
    cond = fig.get("conditions") or {}
    if scope["indicators"]:
        shown = str(fig.get("indicator") or "")
        name = indicators.canonical_name(shown) or shown
        if not any(n == name or n in shown for n in scope["indicators"]):
            return False
    if scope["regions"]:
        labels = " ".join(
            str(x)
            for x in [cond.get("region"), *(r.get("label") for r in fig.get("rows") or [])]
            if x
        )
        if not any(region in labels for region in scope["regions"]):
            return False
    if scope["years"]:
        said = [int(y) for y in timeref.BARE_YEAR.findall(str(cond.get("period") or ""))]
        if not said or not any(min(said) <= y <= max(said) for y in scope["years"]):
            return False
    return True


TALK_MAX_CHARS = 100
TALK_KINDS = ("summary", "question")


def talk_summary_words(question: str) -> bool:
    """요약 · 정리 말(대화 전체를 가리키는)이 문장 어디에든 있나. 문장을 자르지 않고 LLM 에 맡길지만
    정한다 (split_talk). 지표 · 지역 · 연도가 함께 있어도 막지 않는다 ('지금까지 요약해주고 서울
    출생아 수도 구해줘')"""
    q = question.strip()
    return len(q) <= TALK_MAX_CHARS and bool(WHOLE_TALK.search(q))


def parse_requests(raw: str) -> list[dict] | None:
    """split_talk 의 LLM 답 → [{kind, text}] (말한 순서). 쓸 수 없으면 None"""
    objects = qa._json_objects(raw or "")
    items = (objects[0] if objects else {}).get("requests")
    if not isinstance(items, list) or not items:
        return None
    out: list[dict] = []
    for it in items:
        if not isinstance(it, dict) or it.get("kind") not in TALK_KINDS:
            return None
        text = str(it.get("text") or "").strip()
        if it["kind"] == "question" and not text:
            return None
        if it["kind"] == "summary" and any(o["kind"] == "summary" for o in out):
            continue
        out.append({"kind": it["kind"], "text": text if it["kind"] == "question" else ""})
    return out


async def split_talk(question: str, trace: dict) -> list[dict] | None:
    """'앞에서 본 거 정리해주고 혼인도 구해줘'처럼 대화 정리와 새 질문이 섞인 말 → 요청 목록
    (LLM 1회). 정규식으로 자르면 어순이 섞인 말을 놓쳐 LLM 에 맡긴다. 실패하면 None"""
    try:
        raw = await _chat(question, TALK_SPLIT_SYSTEM)
    except Exception as e:
        trace["talk_split"] = {"error": f"{type(e).__name__}: {e}"[:160]}
        return None
    reqs = parse_requests(raw)
    trace["talk_split"] = {"raw": raw[:300], "requests": reqs}
    return reqs


async def _talk_summary(state: dict, question: str, user_id: int | None):
    """대화 정리: 차트 없는 대화 전체 요약 글. 보고서(차트를 담은 PDF)는 '보고서'라고 했을 때
    보고서 에이전트가 만든다 (handle 의 report_router.wants → _agent_turn. 11/30 기능 정의)"""
    if not state.get("last"):
        return _nothing_to_summarize(), state.get("sources") or {}, None
    said = state.get("history") or [answer_line(state["last"])]
    if any((scope := talk_scope(question)).values()):
        # 범위를 말한 정리 ('지금까지 물어본 서울 인구'): 그 범위의 답만
        said = [
            a["line"] for a in state.get("answered") or [] if in_scope(a.get("figure") or {}, scope)
        ]
        flow.add("후속 질문", "대화 정리 범위", f"{scope_text(scope)}: 답 {len(said)}개")
        if not said:
            text = talk_scope_missing(scope)
            return _reuse(state, text, None, SUMMARY), state["sources"], None
    flow.add("후속 질문", "대화 전체 요약", f"답 {len(said)}개")
    return _reuse(state, talk_lines(said), None, SUMMARY), state["sources"], None


def talk_scope_missing(scope: dict[str, set]) -> str:
    return f"지금까지의 답 중 '{scope_text(scope)}'에 해당하는 답이 없습니다."


# 정리 + 질문으로 나눈 뒤 질문 부분을 다시 _turn 에 넣을 때 또 나누지 않게
_talk_split_inner: ContextVar[bool] = ContextVar("ask_talk_split_inner", default=False)


def talk_lines(said: list[str]) -> str:
    if len(said) == 1:
        return said[0]
    return "\n".join([f"지금까지 본 내용 {len(said)}가지입니다.", *(f"- {s}" for s in said)])


def answer_line(last: dict) -> str:
    """답 하나의 핵심 문장 (요약 대상): 요약이 있으면 그 첫 문장, 없으면 답의 첫 단락"""
    return (last.get("summary") or {}).get("headline") or lead(last.get("answer") or "")


def redraw(
    chart: dict | None, view: str, status: str | None, split_by: str | None = None
) -> tuple[dict | None, str]:
    """직전 차트를 view 모양으로. 그 모양으로 못 그리면 그릴 수 있는 기본 모양과 이유를 준다.
    되묻지 않는다: 무엇을 원하는지(그림 바꾸기)는 분명하다.
    split_by: 직전 답이 지표별로 나눈 답이면 "indicator" (값이 여럿이라 '값이 하나라'가 아니다)"""
    if not chart:
        prefix = f"{CHART_CANNOT[view]}. " if view in NAMED_VIEWS else ""
        if status == "ok" and split_by == "indicator":
            # 지표마다 나눠 답한 값은 여럿이다 ('값이 하나라'가 아니다). 단위가 같은 지표는
            # 차트가 있다(charts._indicators): 여기는 단위나 모양(값 · 추이)이 다른 지표다
            shape = "표" if view == "table" else "그래프"
            return None, (
                f"{prefix}직전 답은 단위나 모양(값 · 추이)이 다른 지표들이라 한 {shape}로 "
                "보여 드리지 않습니다. 지표 하나를 '최근 5년 추이로'처럼 기간을 넓히거나 "
                "'서울도 같이'처럼 지역을 더하면 그래프로 보여 드립니다."
            )
        if status == "ok":
            return None, (
                f"{prefix}직전 답은 값이 하나라 그래프로 그릴 수 없습니다. "
                "'최근 5년 추이로'처럼 기간을 넓히거나 '서울도 같이'처럼 지역을 더하면 "
                "그래프로 보여 드립니다."
            )
        return None, f"{prefix}직전 답에는 그래프로 그릴 수치가 없습니다."
    shown, cannot = reshape(chart, view)
    if cannot:
        return shown, f"{cannot}. {chart_name(shown)}로 보여 드립니다."
    if view == "table":
        return shown, "표로 바꿨습니다."
    if view == "chart":
        return shown, f"{chart_name(shown)}로 보여 드립니다."
    return shown, f"{chart_name(shown)}로 바꿨습니다."


def chart_name(chart: dict) -> str:
    view = chart.get("view")
    if view in NAMED_VIEWS:
        return CHART_NAMES[view]
    if charts.crowded(chart):
        return "지역별 꺾은선 그래프"
    if view == "bar":
        return CHART_NAMES[BAR_OF.get(chart["type"], chart["type"])]
    return CHART_NAMES[chart["type"]]


def reshape(chart: dict, view: str) -> tuple[dict, str | None]:
    """차트를 view 모양으로 → (차트, 못 그린 이유). 못 그리면 그릴 수 있는 기본 모양으로 둔다"""
    kind = chart["type"]
    if view == "stack" and kind == "parts":
        view = "bar"  # 구성비 막대가 전체를 쌓아 나눈 막대다
    shown = {**chart, "view": charts.default_view(chart)}
    if view == "chart":
        return shown, None
    if charts.view_fits(chart, view):
        return {**chart, "view": view}, None
    if view == "bar" and kind == "line":
        count = len(chart["series"])
        return shown, f"{count}개 지역을 막대로 그리면 겹쳐 읽기 어렵습니다"
    return shown, CHART_CANNOT[view]


def lead(answer: str) -> str:
    return answer.split("\n\n")[0].strip()


DETAIL_REQUEST = re.compile(r"자세히|자세하게|상세히|상세하게|구체적으로|풀어서")
SPLIT_ASK = re.compile(r"나눠|나누|쪼개|구분해|별\s|별$")
NEW_VIEW = re.compile(r"추이|추세|비교|순위|몇\s*위|가장|제일|구성|별로|마다|어디(?!서)")


def about_last_answer(question: str) -> bool:
    q = question.strip()
    return not (
        len(q) > REPLY_MAX_CHARS
        or indicators.find_in_text(q)
        or ask_followup.has_explicit_year(q)
        or SEX_WORDS.search(q)
        or NEW_VIEW.search(q)
        or SPLIT_ASK.search(q)
        or indicators.find_regions(q)
    )


def detail_request(question: str) -> bool:
    return bool(DETAIL_REQUEST.search(question)) and about_last_answer(question)


_END = r"[\s.!~?ㅎㅋ^]*$"
HELLO = re.compile(r"^\s*(안녕(하세요|하십니까)?|하이|헬로|hi|hello|ㅎㅇ)" + _END, re.I)
THANKS = re.compile(
    r"^\s*(정말\s*|너무\s*)?(고마워요?|고맙습니다|감사(합니다|해요|드려요)?|땡큐|thanks?|thank you"
    r"|ㄳ|ㄱㅅ|수고(하세요|했어요|하셨습니다)?)" + _END,
    re.I,
)
OKAY = re.compile(
    r"^\s*(네|넵|넹|응|ㅇㅇ|ㅇㅋ|오케이|ok|okay|알겠어요?|알겠습니다|알았어요?|좋아요?|굿|good"
    r"|잘\s*가요?|바이|bye)" + _END,
    re.I,
)


def chat_reply(question: str) -> str | None:
    more = "더 궁금한 통계가 있으면 이어서 질문해 주세요."
    if HELLO.search(question):
        return "안녕하세요. 인구 통계를 질문해 주세요 (예: 최근 5년 부산 출생아 수 추이)."
    if THANKS.search(question):
        return f"도움이 되었다니 다행입니다. {more}"
    if OKAY.search(question):
        return f"네. {more}"
    return None


SOURCE_REQUEST = re.compile(
    r"출처|근거|어디서\s*(나온|나왔|가져|난|온)"
    r"|기준이?\s*(뭐|언제|어떻게)|언제\s*기준|계산식|어떻게\s*(계산|구한|구했)"
)
WHICH_DATA = r"(어느|무슨|어떤)\s*(통계표?|자료|조사|데이터)"
WHICH_DATA_ONLY = re.compile(
    rf"^\s*{WHICH_DATA}\s*(이?야|예요|이에요|인가요?|이?지|인지|죠)?\s*[?.!]*$"
)
WHICH_DATA_USED = re.compile(
    rf"(^|\s)(이|그|이거|그거|이건|그건|이게|그게|방금|위|직전|앞)(\s|의\s).*{WHICH_DATA}"
    rf"|{WHICH_DATA}\S*\s*(에서\s*)?(나온|나왔|쓴|썼|가져|만든|계산)"
)
LOOKING_FOR = re.compile(r"있(어|나|니|을까|습니까|는지)|보면|알\s*수|찾")
SOURCE_LINE = re.compile(r"^(※ 계산식:|출처:|통계표:)")


def source_request(question: str) -> bool:
    asked = SOURCE_REQUEST.search(question) or (
        (WHICH_DATA_ONLY.search(question) or WHICH_DATA_USED.search(question))
        and not LOOKING_FOR.search(question)
    )
    return bool(asked) and about_last_answer(question)


def source_text(last: dict) -> str | None:
    lines = [ln for ln in (last.get("answer") or "").split("\n") if SOURCE_LINE.match(ln)]
    if not lines or not last.get("sources"):
        return None
    return "\n".join(["직전 답은 아래 통계표의 수치로 만들었습니다.", *dict.fromkeys(lines)])


WHY_REQUEST = re.compile(r"(^|\s)왜(\s|[?.!~]|$|그래|그런|이래|죠|지\b)|이유|원인|때문|어째서")
NO_CAUSE = "원인이나 정책 효과는 통계 수치만으로 판단할 수 없어 수치 변화만 보여드립니다."


def why_request(question: str) -> bool:
    return bool(WHY_REQUEST.search(question)) and about_last_answer(question)


VIEW_ASK = re.compile(r"추이|변화|추세|비교|차이|순위|몇\s*위|가장|제일|구성|별로|마다|어디")
KEEP_VIEW = ("type", "year", "start_year", "end_year", "level", "sido", "top", "ascending")


TABLE_ASK = re.compile(rf"{WHICH_DATA}|통계표|(통계|자료|조사)(가|는|도)?\s*있")


def table_question(question: str) -> bool:
    return (
        bool(TABLE_ASK.search(question))
        and not indicators.find_in_text(question)
        and not source_request(question)
    )


def summary_text(last: dict, question: str) -> str:
    if last.get("summary"):
        return answer_summary.text(last["summary"], answer_summary.one_line(question))
    return lead(last["answer"])


def state_text(conditions: dict, sources: dict) -> str:
    kinds = {
        "value": "값 하나",
        "trend": "연도별 추이",
        "compare": "지역 비교",
        "rank": "지역 순위",
    }
    rows = [f"{row['name']}: {row['value']}" for row in applied(conditions, sources)]
    kind = conditions.get("type")
    rows.append(f"보는 방식: {kinds.get(kind, '구성비' if kind == 'composition' else kind)}")
    if kind == "rank":
        order = "낮은 순" if conditions.get("ascending") else "높은 순"
        rows.append(f"순위: {order}, {conditions.get('top') or '전체'}개")
    return "\n".join(rows)


def last_text(last: dict | None) -> str:
    if not last:
        return "(없음)"
    lines = [lead(last.get("answer") or "")]
    rows = (last.get("chart") or {}).get("rows") or []
    lines += [f"{i}. {r['label']}: {r['value']}" for i, r in enumerate(rows[:10], start=1)]
    return "\n".join(line for line in lines if line)


def parse_delta(raw: str) -> dict:
    objects = qa._json_objects(raw)
    data = objects[0] if objects else {}
    kind = data.get("request_type")
    changes = data.get("changes") if isinstance(data.get("changes"), dict) else {}
    unclear = data.get("unclear")
    unclear = unclear.strip() if isinstance(unclear, str) and unclear.strip() else None
    if kind not in (CHANGE, CHART, SUMMARY, NEW, REPORT):
        kind = NEW
    chart = data.get("chart") if data.get("chart") in CHART_VIEWS else None
    # HCX가 그림 모양을 조건에 넣기도 한다 ("type": "bar" · "chart": "table"). 맞지 않는 type이
    # 남으면 apply_changes가 보는 방식을 다시 맞추는 단계(_retype)를 건너뛴다.
    # type 에 글자 대신 객체({"from": ..., "to": ...})를 넣기도 해서 글자일 때만 TYPES 와 비교한다
    changes = dict(changes)
    for key in ("type", "chart"):
        value = changes.get(key)
        if key in changes and (key == "chart" or not (isinstance(value, str) and value in TYPES)):
            changes.pop(key)
            chart = chart or (value if value in CHART_VIEWS else None)
    if kind == CHANGE and not changes and not unclear:
        kind = CHART if chart else NEW
    return {"request_type": kind, "changes": changes, "chart": chart, "unclear": unclear}


RESTATE_RELATIONS = ("followup", "new", "unclear", REPORT)
RELATIVE_WORD = re.compile(r"(?:작년|지난해|재작년|올해|금년)(?:에|의|은|는)?\s*")


async def restate(state: dict, question: str, trace: dict) -> dict:
    """이어 묻기 LLM 복원 (FOLLOW_RESTATE): 직전 질문 · 조건 · 답을 주고 relation 과
    혼자 서는 완전한 질문을 받는다 → {"relation", "question", "why"}. 못 읽으면 relation 은 빈 글"""
    recent = state.get("recent") or []
    system = (
        RESTATE_SYSTEM.replace("{PREV_QUESTION}", recent[-1] if recent else "(없음)")
        .replace("{STATE}", state_text(state["conditions"], state["sources"]))
        .replace("{LAST}", last_text(state.get("last")))
    )
    raw = await _follow_chat(question, system)
    trace["restate_raw"] = raw
    return parse_restate(raw)


def parse_restate(raw: str) -> dict:
    objects = qa._json_objects(raw)
    data = objects[0] if objects else {}
    relation = str(data.get("relation") or "").strip().lower()
    return {
        "relation": relation if relation in RESTATE_RELATIONS else "",
        "question": " ".join(str(data.get("question") or "").split()),
        "why": str(data.get("why") or "").strip(),
    }


def verify_restate(r: dict, conditions: dict, question: str) -> tuple[str, str, str]:
    """LLM 결정의 코드 확인 (뜻 판단은 하지 않는다) → (relation, 쓸 질문, 확인 메모).
    · 읽지 못했거나 문장이 비면 새 말 그대로 새 질문
    · followup 인데 복원 문장에 직전 지표(이름 · 별칭 · 말)가 없으면 새 질문으로
    · followup 인데 연도가 빠졌고 직전에 연도가 있으면 직전 기간을 앞에 붙인다 (상대 시점 그대로)"""
    relation, restored = r.get("relation") or "", r.get("question") or ""
    if relation == "unclear":
        return relation, "", ""
    if not relation or not restored:
        return "new", question, "복원 못 읽음 → 새 말 그대로"
    if (n := recent_years(question)) and not names_indicator(question, {}):
        # "최근 5년은?"의 기간도 코드가 센다: HCX가 "2023년부터 2020년까지"처럼 거꾸로 적기도 한다.
        # 숫자 연도를 지우고 '최근 N년'을 앞에 두면 새 질문 경로가 자료 마지막 해까지 N개 해로 푼다
        bare = re.sub(r"\d{4}\s*년\s*(?:부터|에서|~|까지|과|와|이랑|에)?\s*", "", restored)
        # LLM이 이미 쓴 '최근 N년(간)'도 지운다: 앞에 다시 붙이면 '최근 10년 최근 10년간'이 된다
        bare = re.sub(r"최근\s*\d{1,2}\s*년\s*(?:간|동안|치)?\s*", "", bare)
        bare = re.sub(r"\s{2,}", " ", bare).strip()
        return relation, f"최근 {n}년 {bare}", f"상대 기간은 코드로 최근 {n}년"
    if year := follow_year(question, conditions):
        # 새 말의 상대 시점("작년은?")은 코드가 오늘 기준으로 센다 (상대 연도 원칙). HCX는 직전
        # 연도에서 1을 빼 쓰기도 한다
        if re.search(r"\d{4}\s*년", restored):
            restored = re.sub(r"\d{4}(\s*년)", lambda m: f"{year}{m[1]}", restored, count=1)
        else:
            bare = RELATIVE_WORD.sub("", restored).strip()
            restored = f"{year}년 {bare}"
        return relation, restored, f"상대 시점은 코드로 {year}년"
    if relation == "followup":
        prev = str(conditions.get("indicator") or conditions.get("term") or "")
        names = {n for *_, n in indicators.find_in_text(restored) or []}
        compact = restored.replace(" ", "")
        if prev and prev not in names and prev.replace(" ", "") not in compact:
            return "new", restored, f"복원 문장에 직전 지표({prev})가 없음 → 새 질문"
        if not re.search(
            r"\d{4}\s*년|작년|지난해|재작년|올해|금년|최근|년\s*전|년간|년\s*동안", restored
        ):
            if period := period_text(conditions):
                return relation, f"{period} {restored}", f"직전 기간 {period} 붙임"
    return relation, restored, ""


# unclear 일 때 사용자에게 보이는 문장. LLM 의 why 는 판단 메모라 화면에 내지 않고 기록에만 둔다
RESTATE_UNCLEAR = "앞 대화에서 무엇을 가리키는지 알 수 없습니다."


def restate_outcome(r: dict, raw: str | None) -> str:
    """복원 결과를 어떻게 쓸까 → "ok" · "unclear" · "failed".
    · failed: 호출 실패 · JSON 이 없음 · 문장은 있는데 relation 이 셋 중 하나가 아님 → 기존 경로로
    · unclear: JSON 은 읽혔는데 문장을 채우지 못함 → 되묻기. LLM 이 무엇을 가리키는지 못 찾은 것이다
      ("거기는 작년에?")"""
    if not qa._json_objects(raw or ""):
        return "failed"
    if r.get("relation") == REPORT:  # 지금까지의 답을 묶어 달라는 말: 문장이 없는 게 정상
        return REPORT
    if r.get("relation") == "unclear" or not r.get("question"):
        return "unclear"
    return "ok" if r.get("relation") else "failed"


async def _sure_rule(state: dict, question: str) -> str | None:
    """LLM 복원보다 먼저 쓸 '확실한' 코드 규칙이 이 말을 잡는가 → 규칙 이름 (아니면 None).
    확실한 규칙: 비율 후속 · 지역만 · 구별로. 구성비로는 규칙이 틀릴 수 있어 넣지 않는다.
    기존 경로가 구성비로를 먼저 보므로 그 말이면 규칙으로 보내지 않는다. 직전 답이 정상(ok)이
    아니면(거절 · 표 안내 뒤) 쓰지 않는다: 거절된 조건을 이어받지 않게.
    develop 의 후속 질문 규칙(출생성비 반대로 · N명 기준 · 연도만 · 끝 연도를 정한 기간)도
    기존 경로가 코드로 처리하므로 같은 조건에서 복원보다 먼저 본다. 판정은 기존 경로와 같은 식"""
    if (state.get("last") or {}).get("status") != "ok" or composition_request(question):
        return None
    if qa.BIRTH_RATIO_OPPOSITE.get(state["conditions"].get("indicator")):
        if BIRTH_RATIO_REVERSE_REPLY.fullmatch(question):
            return "출생성비 반대로"
        if BIRTH_RATIO_COUNT_REPLY.fullmatch(question):
            return "출생성비 기준 인원"
    if YEAR_ONLY_REPLY.fullmatch(question):
        return "연도만"
    if month_reply(question):
        return "달만"
    if await asyncio.to_thread(ratio_followup, question, state):
        return "비율 후속"
    if await asyncio.to_thread(region_split_changes, question, state["conditions"]):
        return "구별로"
    if await asyncio.to_thread(region_only_changes, question, state["conditions"]):
        return "지역만"
    if not names_indicator(question, {}) and any(
        r["kind"] == "span_until" for r in timeref.find(question)
    ):
        return "끝 연도 기간"
    return None


async def _restated(
    state: dict, question: str, user_id: int | None
) -> tuple[dict, dict, str | None] | None:
    """FOLLOW_RESTATE: LLM 복원 → 코드 확인 → 복원 문장을 새 질문 경로로.
    복원을 쓸 수 없으면 None: 호출한 _turn 이 기존 경로(코드 규칙 + 변경 추출)로 이어 간다.
    새 말만 새 질문으로 보내면 직전 대화를 잃는다 ("2020년은?")"""
    trace: dict = {}
    try:
        r = await restate(state, question, trace)
    except Exception:
        logger.exception("이어 묻기 복원 실패 → 기존 경로")
        r = {"relation": "", "question": "", "why": "호출 실패"}
    outcome = restate_outcome(r, trace.get("restate_raw"))
    if outcome == "failed":
        # LLM 이 실제로 무엇을 냈는지 기록에 남긴다 (다음 경로의 trace 에는 restate 가 붙지 않는다)
        raw = trace.get("restate_raw")
        said = f"원문: {raw}" if raw else r.get("why") or "응답 없음"
        flow.add("이어 묻기 판단", "실패", f"{said} → 기존 경로")
        return None
    if outcome == REPORT and await asyncio.to_thread(
        asks_new_numbers, question, state.get("answered")
    ):
        flow.add("이어 묻기 판단", "report 아님", "지표 · 연도를 말함 → 기존 경로")
        return None
    if outcome == REPORT:
        flow.add("이어 묻기 판단", REPORT, r.get("why") or "지금까지의 답을 묶어 달라는 말")
        return await _talk_summary(state, question, user_id)
    if outcome == "unclear":
        r = {**r, "relation": "unclear"}
    relation, restored, note = verify_restate(r, state["conditions"], question)
    flow.add("이어 묻기 판단", relation, " · ".join(x for x in (restored, r.get("why"), note) if x))
    if relation == "unclear":
        res = _unclear(state, RESTATE_UNCLEAR)
        res["trace"] = {"restate": {**r, "note": note, **trace}}
        return res, state["sources"], None
    res, sources, notice = await _new(restored, state)
    res["request_type"] = CHANGE if relation == "followup" else NEW
    res["question"] = restored
    if isinstance(res.get("trace"), dict):
        res["trace"]["restate"] = {**r, "note": note, "asked": question, **trace}
    return res, sources, notice


async def extract(state: dict, question: str, trace: dict) -> dict:
    system = (
        FOLLOW_SYSTEM.replace("{STATE}", state_text(state["conditions"], state["sources"]))
        .replace("{LAST}", last_text(state.get("last")))
        .replace("{INDICATORS}", ", ".join(indicator_names(state["conditions"])))
    )
    raw = await _chat(question, system)
    trace["follow_raw"] = raw
    return parse_delta(raw)


def indicator_names(conditions: dict) -> list[str]:
    names = list(indicators.specs())
    current = conditions.get("indicator")
    if conditions.get("dynamic_spec") and current and current not in names:
        names.append(current)
    return names


async def _follow_chat(prompt: str, system: str) -> str:
    """이어 묻기 복원 LLM (FOLLOW_LLM). hcx 는 변경 추출과 같은 _chat, gemma 는
    재계획 · 판정과 같은 GemmaClient. gemma 실패를 HCX 로 넘기지 않는다
    (부른 쪽이 실패로 처리한다)"""
    if get_settings().follow_llm != "gemma":
        return await _chat(prompt, system)
    result = await search_llm.GemmaClient(retry_waits=()).chat(
        qa.MODEL,
        [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        thinking={"effort": "none"},
        maxCompletionTokens=FOLLOW_MAX_TOKENS,
        temperature=0,
    )
    return result.content


@llm_calls.staged("follow_up")
async def _chat(prompt: str, system: str) -> str:
    result = await HcxClient().chat(
        qa.MODEL,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": [{"type": "text", "text": prompt}]},
        ],
        thinking={"effort": "none"},
        topP=0.8,
        topK=0,
        maxCompletionTokens=FOLLOW_MAX_TOKENS,
        temperature=0.1,
        repetitionPenalty=1.1,
    )
    return result.content


def _reuse(state: dict, answer: str, chart: dict | None, request_type: str) -> dict:
    last = state["last"]
    return {
        "summary": last.get("summary"),
        "status": last.get("status"),
        "answer": answer,
        "parsed": state["conditions"],
        "result": {"status": last.get("status"), "reused": True},
        "sources": last.get("sources") or [],
        "chart": chart,
        "request_type": request_type,
        "trace": {},
    }


def _unclear(state: dict, reason: str) -> dict:
    return {
        "status": "unclear",
        "answer": f"{reason} 바꿀 조건을 다시 말씀해 주세요 (예: 서울도 같이, 2022년만, 남자만).",
        "parsed": state["conditions"],
        "result": {"status": "unclear", "reason": reason},
        "sources": [],
        "chart": None,
        "request_type": UNCLEAR,
        "trace": {},
    }


def _chat_answer(state: dict | None, reply: str) -> dict:
    return {
        "status": "chat",
        "answer": reply,
        "parsed": (state or {}).get("conditions") or {},
        "result": {"status": "chat"},
        "sources": [],
        "chart": None,
        "request_type": CHAT,
        "trace": {},
    }


def _nothing_to_summarize() -> dict:
    reason = "요약할 답이 아직 없습니다."
    return {
        "status": "unclear",
        "answer": f"{reason} 먼저 통계 질문을 해 주세요 (예: 최근 5년 부산 출생아 수 추이).",
        "parsed": {},
        "result": {"status": "unclear", "reason": reason},
        "sources": [],
        "chart": None,
        "request_type": UNCLEAR,
        "trace": {},
    }


async def _answer(conditions: dict, trace: dict | None = None, question: str = "") -> dict:
    """question 을 주면 사전 답에 사전 게이트를 돌린다 (qa.answer)"""
    trace = trace if trace is not None else {}
    res = await (
        qa.answer(conditions, trace, question) if question else qa.answer(conditions, trace)
    )
    res["chart"] = charts.build(res.get("result"))
    return res


CELL_FILTER = re.compile(r"c(\d+)_id")


async def _survey_by_sex(conditions: dict, question: str, trace: dict) -> dict | None:
    """조사 문항 답에서 성별만 바꾸거나 남녀로 나눠 물음: 같은 표의 그 성별 응답 비율로 답한다"""
    spec = conditions.get("dynamic_spec")
    if not dynamic_indicator.survey_by_sex(spec):
        return None
    res = await run_in_threadpool(dynamic_indicator.parts_answer, conditions, spec, question)
    if res.get("status") != "ok":
        return None
    res.update(trace=trace, chart=charts.build(res["result"]))
    return res


async def _other_sex_table(conditions: dict, trace: dict) -> dict | None:
    """성별마다 표가 따로인 통계('…(남)' · '…(여)')에서 성별만 바꿔 물음: 짝이 되는 표의 같은 칸으로
    답한다. 표를 다시 찾으면 이름이 비슷한 다른 통계가 잡힌다. 짝이 없으면 None"""
    spec = conditions.get("dynamic_spec") or {}
    if len(spec.get("sources") or []) != 1 or qa._dynamic_fits(conditions):
        return None
    source = spec["sources"][0]
    tables = await search.load_tables()
    here = next((t for t in tables if t["tbl_id"] == source["table"]), None)
    want = conditions.get("sex") or "계"
    if here is None or here.get("sex") in (None, want):
        return None
    same = ("family_id", "target", "edition")
    there = next(
        (t for t in tables if t["sex"] == want and all(t[k] == here[k] for k in same)), None
    )
    cells = {
        m[1]: v for k, v in (source.get("filters") or {}).items() if (m := CELL_FILTER.match(k))
    }
    if there is None or not all(isinstance(v, str) for v in cells.values()):
        return None
    entry = {"tbl_nm": there["table_name"], "sex": want, "target": there["target"]}
    scope = {"sex": want if want != "계" else None}
    slots = {
        "table_name": entry["tbl_nm"],
        "table_words": [entry["tbl_nm"], entry["target"]],
        "table_chosen": True,
        **dynamic_indicator.table_scope(entry, scope),
    }
    trace.setdefault("dynamic", [])
    # 읽을 칸은 정해져 있다: 지표 이름('… 중 기타')의 글자로 다른 칸을 고르지 않게 이름을 비운다
    q = {**conditions, "dynamic_spec": None, "indicator": "", "term": ""}
    try:
        res, _ = await dynamic_indicator._try(
            there["tbl_id"],
            there["org_id"],
            inherited_question(q),
            q,
            trace,
            {int(no): code for no, code in cells.items()},
            slots,
        )
    except Exception:
        logger.exception("성별이 다른 짝 표 계산 실패: %s", there["tbl_id"])
        return None
    if not res or res.get("status") != "ok":
        return None
    flow.add("후속 질문", "성별이 다른 짝 표", there["tbl_id"])
    res["chart"] = charts.build(res.get("result"))
    return res


HOUSEHOLD_AGE_TABLE = "DT_1PL1502"
HOUSEHOLD_AGE_RATIO = re.compile(
    r"^\s*(?P<year>(?:19|20)\d{2})\s*년\s+(?P<region>.+?)\s+"
    r"(?:전체\s*)?1\s*인\s*가구(?:\s*수)?\s*(?:중(?:에서|에)?|가운데)\s*"
    r"(?P<age>.+?)\s*(?:의\s*)?(?:비율|비중)(?:은|이|는)?"
    r"(?:\s*(?:얼마|몇\s*퍼센트)(?:야|예요)?)?\s*[?.!]*\s*$"
)


async def _household_age_ratio(question: str) -> dict | None:
    match = HOUSEHOLD_AGE_RATIO.fullmatch(question)
    if not match:
        return None
    age = qa.agegroup.native_to_digits(match["age"].strip())
    spans = qa.age_spans(age)
    if len(spans) != 1 or spans[0][:2] != (0, len(age)):
        return None
    band = spans[0][2]
    region, year = match["region"].strip(), int(match["year"])
    try:
        table = await run_in_threadpool(lookup._table, HOUSEHOLD_AGE_TABLE)
        start, end = table.get("start_year"), table.get("end_year")
        if start is None or end is None or not start <= year <= end:
            return None
        resolved = await run_in_threadpool(indicators.resolve_region, region, year, sigungu=True)
    except Exception:
        logger.exception("인구총조사 1인 가구 비율의 표·지역 확인 실패")
        return None
    if resolved["status"] != "ok":
        return None

    term = f"1인 가구 중 {indicators.age_label(band)} 비율"
    parsed = {
        "type": "value", "indicator": term, "term": term, "regions": [region],
        "year": year, "ages": [band], "sex": "계",
    }  # fmt: skip
    canonical = inherited_question(parsed)
    trace: dict = {"dynamic": []}
    try:
        res, _ = await dynamic_indicator._try(
            HOUSEHOLD_AGE_TABLE,
            "101",
            canonical,
            parsed,
            trace,
            {},
            {"table_name": table["tbl_nm"]},
        )
    except Exception:
        logger.exception("인구총조사 1인 가구 비율 계산 실패")
        res = None
    if res is not None:
        res["chart"] = charts.build(res.get("result"))
        return res

    found = {
        "status": "ok",
        "answer": (
            "해당 비율의 분자와 분모는 인구총조사의 "
            "성 및 연령별 1인 가구 표에서 확인할 수 있습니다."
        ),
    }
    res = table_guide.tables_answer(found, {"parsed": parsed})
    res["trace"] = trace
    res["sources"] = [
        {
            "name": f"인구총조사, {table['tbl_nm']} ({HOUSEHOLD_AGE_TABLE})",
            "tbl_id": HOUSEHOLD_AGE_TABLE,
            "basis": "인구총조사",
            "url": indicators.KOSIS_URL.format(org_id="101", tbl_id=HOUSEHOLD_AGE_TABLE),
        }
    ]
    await _attach_cards(res, canonical)
    return res


def _prefetch(question: str) -> None:
    """질문 문장만 쓰는 Gemma 호출(슬롯 추출 · 복합 판별)을 질문 이해(HCX)와 함께 시작해 둔다
    (app/services/prefetch.py). Gemma 를 못 쓰면 시작하지 않는다. 질문 이해를 Gemma 한 번으로
    합칠 때(UNDERSTAND_MERGED=gemma)는 슬롯도 거기서 나와 슬롯은 미리 부르지 않는다"""
    from app.services import composite
    from app.services import slots as slot_parser

    if not prefetch.usable():
        return
    if get_settings().understand_merged != "gemma":
        slot_parser.begin(question)
    composite.begin(question)
    asked_mod.begin(question)


async def _new(
    question: str,
    state: dict | None,
    *,
    scoped_age_ratio: bool = False,
    said_alone: str = "",
    subject: str = "",
) -> tuple[dict, dict, str | None]:
    kept: dict[str, Any] = {}
    prev = state["conditions"] if state and state.get("conditions") else None

    if census := await _household_age_ratio(question):
        census.update(request_type=NEW, question=question)
        return census, sources_of(question, census["parsed"]), None

    def adjust(parsed: dict) -> dict:
        kept["original"] = parsed
        kept["sources"] = sources_of(question, parsed)
        if prev:
            parsed, kept["sources"] = inherit(
                parsed, kept["sources"], prev, state["sources"], question, said_alone, subject
            )
        if scoped_age_ratio:
            parsed.update(unsupported=True, cross=None, indicators=None, dynamic_spec=None)
            parsed["scoped_age_ratio"] = True
            if parsed.get("type") not in ("trend", "compare"):
                parsed["type"] = "value"
        return parsed

    if refused := await table_guide.off_domain_early(question):
        flow.add("범위 검사", refused.get("status"), "인구 통계에 없는 주제 (질문 이해 전에 거절)")
        refused["request_type"], refused["question"] = NEW, question
        return refused, {}, None
    _prefetch(question)
    res = await qa.ask(question, adjust=adjust)
    # 복합 답은 질문 글로 계획해 계산한다: 앞 질문에서 이어받은 조건(기간 · 지역 · 성별)이 아니라
    # 질문 그대로의 이해로 값을 가져오고, 이어받았다고 알리지 않는다
    stated = kept.get("original") or res.get("parsed") or {}
    if alt := await _composite(question, {**res, "parsed": stated}, state):
        res = alt
        kept["sources"] = sources_of(question, stated)
    parsed = res.get("parsed") or {}
    sources = kept.get("sources") or sources_of(question, parsed)
    notice = inherited_notice(parsed, sources)
    if parsed.get("housing_condition"):
        when = period_text(parsed) if sources.get("period") == "inherited" else None
        regions = parsed.get("regions") or [] if sources.get("regions") == "inherited" else []
        res["search_question"] = " ".join(filter(None, (when, ", ".join(regions), question)))
    elif sources.get("indicator") == "inherited" and not scoped_age_ratio:
        res["search_question"] = inherited_question(parsed)
    if res.get("status") in {
        "out_of_range",
        "region_not_in_year",
        "missing_data",
        "no_region_level",
    }:
        inherited = res.get("parsed") or {}
        for conditions, retry_sources, dropped in without_inherited(
            inherited, kept.get("original") or {}, sources
        ):
            again = await qa.answer(conditions, res.get("trace"), question)
            if again.get("status") != "ok":
                continue
            res, sources = again, retry_sources
            messages = [inherited_notice(res["parsed"], sources)]
            if "period" in dropped:
                messages.append("앞 질문의 기간으로는 자료가 없어 기본 기간으로 답했습니다.")
            if "regions" in dropped:
                old = ", ".join(inherited.get("regions") or [])
                new = ", ".join(conditions.get("regions") or []) or "전국"
                messages.append(f"앞 질문의 지역({old})으로는 자료가 없어 {new}으로 답했습니다.")
            notice = " ".join(filter(None, messages))
            break
    res["chart"] = charts.build(res.get("result"))
    res["request_type"] = NEW
    return res, sources, notice


def _ranked_by_other(question: str, scope, parsed: dict, trace: dict) -> bool:
    """'상위 N개 시도의 …'인데 복합 계산이 답을 못 냈을 때 사전 답을 버리고 답변 불가로 할지.
    순위 기준과 물은 지표가 다를 때만('인구 상위 3개 시도의 고령인구 비율': 사전은 고령인구 비율
    상위 3곳이라 다른 시도를 답한다). 같으면('상위 5개 시도의 출생아 수') 사전의 순위 답이 맞다.
    질문 글자만 보고 단순 순위 질문까지 답변 불가로 바꾸지 않는다
      계획기가 여러 단계 계획을 세웠다가 실패 → 답변 불가
      계획기가 '단순'이라 함 → 사전 답
      계획을 못 세움 → '상위' 앞에서 지표 사전으로 찾은 지표가 물은 지표와 다르면 답변 불가"""
    from app.services import composite

    steps = ((trace or {}).get("composite") or {}).get("steps")
    if steps:
        return not composite.simple_plan(steps)
    before = question[: scope.start()]
    found = {indicators.canonical_name(n) or n for _, _, n in indicators.find_in_text(before)}
    asked = indicators.canonical_name(parsed.get("indicator") or "") or parsed.get("indicator")
    return bool(found - {asked})


async def _composite(question: str, res: dict, state: dict | None) -> dict | None:
    """복합 질문: Gemma 판별이 복합이라 하면 통계표를 찾아 계산 계획(steps)으로 답한다.
    계획이 단순하거나(연산 하나) 못 세우거나 값을 못 내면 None (사전 답이 그대로)"""
    from app.services import composite

    parsed = res.get("parsed") or {}
    if res.get("clarification") or res.get("status") in table_guide.REFUSED:
        return None
    trace = res.get("trace") or {}
    ranked_scope = composite.RANKED_SCOPE.search(question)
    # 값의 조건을 만족하는 지역을 묻는 말('…보다 많은 시도는')은 판별 LLM 없이 복합으로 본다:
    # 사전 경로는 지역 하나(전국)의 값이나 전체 순위로 답해 조건을 거르지 않는다
    filter_scope = composite.FILTER_SCOPE.search(question)
    if filter_scope and (trace.get("dict_meaning") or {}).get("same") is True:
        # (12/01) 뜻 대조가 질문 전체를 사전 지표와 같은 통계라고 했다: '…보다 많은'이 그
        # 지표의 정의에 든 말일 수 있다 ('전입이 전출보다 많은' = 순이동). 글자만으로 복합이라
        # 정하지 않고 아래 판별(LLM)에 맡긴다. 맞는 사전 순위 답을 버리고 같은 칸끼리 빼 0 을 냈다
        filter_scope = None
    gated = ranked_scope or filter_scope
    if not gated and not await composite.is_composite(question, trace):
        return None
    why = "값의 조건을 만족하는 지역을 물음" if filter_scope and not ranked_scope else ""
    why = why or str((trace.get("composite_gate") or {}).get("why") or "")
    flow.add("복합 판별", "복합", why[:120])
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    try:
        found = _keep(await table_guide.find_tables(question, sid, None, None))
        alt = await composite.answer(question, parsed, found, trace)
    except Exception as e:
        if composite.busy(e):
            raise
        logger.exception("복합 질문 계산 실패")
        alt = None
    steps = (trace.get("composite") or {}).get("steps")
    if (
        alt is None
        and filter_scope
        and not ranked_scope
        and parsed.get("dictionary_shortcut")
        and steps
        and composite.simple_plan(steps)
    ):
        # (12/01) 계획기가 '연산 하나뿐인 단순 질문'이라 했고, 사전 답은 게이트가 질문의 조건을
        # 모두 담았다고 본 답이다: '…보다 많은'은 걸러 낼 조건이 아니라 그 지표의 뜻이었다
        # ('전입이 전출보다 많은' = 순이동). 글자만 보고 거절하지 않고 사전 답을 둔다
        flow.add("복합 계산", "사전 답 유지", "계획이 단순 · 사전 답이 조건을 모두 담음")
        return None
    if alt is None and filter_scope and not ranked_scope:
        flow.add("복합 계산", "답변 불가", "조건을 만족하는 지역을 고르지 못함")
        return {
            "status": "partial_match",
            "answer": "질문의 조건을 만족하는 지역을 골라 계산하지 못했습니다.",
            "parsed": parsed,
            "result": {"status": "partial_match", "final": True},
            "sources": [],
            "trace": trace,
        }
    if alt is None:
        if not ranked_scope or not _ranked_by_other(question, ranked_scope, parsed, trace):
            return None
        flow.add("복합 계산", "답변 불가", "요청한 순위에 해당하는 지역의 값을 확인하지 못함")
        return {
            "status": "partial_match",
            "answer": "요청하신 순위에 해당하는 지역을 골라 해당 통계를 계산하지 못했습니다.",
            "parsed": parsed,
            "result": {"status": "partial_match", "final": True},
            "sources": [],
            "trace": trace,
        }
    if dropped := _indicators_dropped_by(res, alt):
        # 사전이 물은 지표를 모두 답했는데 복합 계획의 답이 그 일부만 담으면 사전 답을 둔다
        # ('출생아 수와 사망자 수 상위 5개 시도'의 계획이 마지막 단계만 남기는 경우)
        trace["composite_kept_dictionary"] = {"dropped": sorted(dropped)}
        return None
    alt["search_session"] = sid
    alt["trace"] = trace
    return alt


def _answered_indicators(result: dict | None) -> set[str]:
    result = result or {}
    if result.get("split_by") == "indicator":
        return {p.get("indicator") for p in result.get("split") or [] if p.get("status") == "ok"}
    if result.get("status") == "ok" and result.get("indicator"):
        return {result["indicator"]}
    return set()


def _indicators_dropped_by(res: dict, alt: dict) -> set[str]:
    """사전 답이 지표마다 답한 것 중 복합 답에 없는 지표 (복합 답이 사전 답의 일부일 때만)"""
    if res.get("status") != "ok":
        return set()
    mine = _answered_indicators(res.get("result"))
    theirs = _answered_indicators(alt.get("result"))
    if len(mine) < 2 or not theirs or not theirs < mine:
        return set()
    return mine - theirs


async def _separate_measures(question, measures, state, user_id):
    if refused := await table_guide.off_domain_early(question):
        flow.add("범위 검사", refused.get("status"), "인구 통계에 없는 주제 (질문 이해 전에 거절)")
        refused.update(request_type=NEW, question=question)
        return refused, {}, None

    async def answer_measure(name, asked):
        res, sources, _ = await _new(asked, state, subject=name)
        await _attach_tables(res, None, asked, user_id)
        return res, sources

    outcomes = await asyncio.gather(
        *(answer_measure(name, asked) for name, asked in measures), return_exceptions=True
    )
    answers = []
    primary = None
    measure_conditions = {}
    errors = []
    for (name, _), outcome in zip(measures, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            logger.error("묶음 질문 계산 실패: %s", name, exc_info=outcome)
            errors.append(outcome)
            failure = {}
            if isinstance(outcome, HcxError) and outcome.is_rate_limit:
                wait = f" (약 {math.ceil(outcome.retry_after)}초 뒤)" if outcome.retry_after else ""
                failure = {
                    "status": "rate_limited",
                    "answer": "요청 한도에 도달했습니다. 잠시 후 다시 질문해 주세요." + wait,
                }
            answers.append((name, failure))
            continue
        res, sources = outcome
        answers.append((name, res))
        if res.get("status") == "ok" and res.get("result") and not res.get("clarification"):
            if primary is None:
                primary = res, sources
            measure_conditions[name] = effective(res.get("parsed") or {}, res["result"])

    if primary is None:
        first = next((out for out in outcomes if not isinstance(out, BaseException)), None)
        if first is None:
            raise errors[0]
        res, sources = first
        if not res.get("clarification"):
            res["answer"] = "\n\n".join(
                f"{name}\n{sub.get('answer') or '계산하지 못했습니다.'}" for name, sub in answers
            )
            res["question"] = question
        return res, sources, None

    res, sources = primary
    parsed = {**res["parsed"], "grounded": True}
    combined = multi_indicator.side_by_side(
        question, parsed, answers, res.get("trace") or {}, allow_partial=True
    )
    # 지표마다 따로 물어 답한 조건(답한 시점으로 맞춘 것)을 남긴다: 이어 묻는 말이 지표마다 그
    # 조건으로 다시 계산한다
    names = combined["parsed"].get("indicators") or []
    if len(kept := {n: measure_conditions[n] for n in names if n in measure_conditions}) > 1:
        combined["parsed"]["measure_conditions"] = kept
    combined.update(question=question, request_type=NEW, chart=charts.build(combined["result"]))
    return combined, sources, None


def _clarification_answer(question: str, clarification: dict) -> dict:
    return {
        "status": "clarify_question",
        "answer": clarification["prompt"],
        "parsed": {},
        "result": {"status": "clarify_question"},
        "sources": [],
        "chart": None,
        "trace": {},
        "question": question,
        "request_type": REPLY,
        "clarification": clarification,
    }


async def _clarified(question: str, state: dict):
    regions = await asyncio.to_thread(indicators.find_regions, question)
    if clarification := question_clarify.detect(question, regions):
        return _clarification_answer(question, clarification), {}, None
    res, sources, notice = await _new(question, state.get("clarification_context"))
    res["request_type"], res["question"] = REPLY, question
    return res, sources, notice


def _one_place(name: str) -> bool:
    return indicators.resolve_region(name)["status"] == "ok"


def _gave_up_asking(pending: dict) -> bool:
    return (pending.get("count") or 1) >= question_clarify.MAX_ASKS


async def _after_asking(original: str, kind: str, user_id: int | None):
    if kind == "move_scope":
        told = f"범위를 알아듣지 못해 '{question_clarify.MOVE_OPTIONS[1]}'으로 답했습니다."
        return await _movement(original, "exclude", user_id, told)
    if kind in ("table_cell", "alternative"):
        return await _find_tables(original, None, user_id)
    return (
        {
            "status": "unknown_region",
            "answer": "어느 지역인지 알 수 없어 답하지 못했습니다. "
            "지역 이름을 넣어 다시 질문해 주세요 (예: 수원시 인구).",
            "parsed": {},
            "result": {"status": "unknown_region"},
            "sources": [],
            "chart": None,
            "trace": {},
            "question": original,
            "request_type": REPLY,
        },
        {},
        None,
    )


MOVE_INDICATOR = {"exclude": "전출자 수", "include": "이동자 수", "nation": "이동자 수"}
MOVE_TYPES = ("value", "trend", "compare", "rank")


async def _movement(question: str, scope: str, user_id: int | None, told: str | None = None):
    indicator = MOVE_INDICATOR[scope]

    def adjust(parsed: dict) -> dict:
        kind = parsed.get("type") if parsed.get("type") in MOVE_TYPES else "value"
        return {**parsed, "indicator": indicator, "type": kind}

    res = await qa.ask(question, adjust=adjust)
    if res.get("status") == "ok":
        res["chart"] = charts.build(res.get("result"))
        res.update(question=question, request_type=REPLY)
        return res, sources_of(question, res.get("parsed") or {}), told
    return await _movement_tables(question_clarify.merge_scope(question, scope), user_id, told)


async def _find_tables(question: str, state: dict | None, user_id: int | None):
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    found = await table_guide.find_tables(question, sid, None, user_id)
    res = table_guide.tables_answer(found)
    res.update(question=question, request_type=NEW, search_session=sid)
    return res, {}, None


async def _movement_tables(question: str, user_id: int | None, told: str | None = None):
    sid = table_guide.new_search_session()
    found = await table_guide.find_tables(question, sid, None, user_id)
    res = table_guide.tables_answer(found)
    res.update(question=question, request_type=REPLY, search_session=sid)
    return res, {}, " ".join(filter(None, [told, "수치로 답하지 못해 통계표를 찾았습니다."]))


async def _turn(
    state: dict | None, question: str, selections: dict | None = None, user_id: int | None = None
) -> tuple[dict, dict, str | None]:
    progress.now(progress.UNDERSTAND)
    if refusal.instruction_request(question):
        flow.add("통계 질문 검사", "not_statistics", "내부 지시 요청")
        return (
            {
                "status": "not_statistics",
                "answer": refusal.INSTRUCTION_REFUSAL,
                "parsed": {},
                "result": {"status": "not_statistics"},
                "sources": [],
                "chart": None,
                "request_type": UNCLEAR,
                "trace": {"instruction_request": True},
            },
            {},
            None,
        )
    pending = (state or {}).get("pending")
    if pending and pending.get("missing") == "question_clarification":
        original = pending["original_question"]
        kind = pending["clarification"]["kind"]
        choice = question
        if selections and selections.get("clarification_kind") == kind:
            choice = selections.get("clarification_value") or question
        if kind == "local_region":
            regions = await asyncio.to_thread(indicators.find_regions, choice)
            has_indicator = bool(indicators.find_in_text(choice))
            region = question_clarify.region_reply(choice, regions, has_indicator)
            if region:
                region = (
                    await asyncio.to_thread(question_clarify.place_order, regions, _one_place)
                    or region
                )
            name = None if region or has_indicator else question_clarify.bare_region(choice)
            if name:
                found = await asyncio.to_thread(indicators.resolve_region, name)
                if found["status"] == "ok":
                    region = found["display"]
                elif found["status"] == "ambiguous_region" and not _gave_up_asking(pending):
                    again = {
                        "kind": "local_region",
                        "prompt": josa(f"'{name}'", "은는")
                        + " 여러 곳에 있습니다. 어느 지역인가요?",
                        "options": list(found["candidates"]),
                    }
                    return _clarification_answer(original, again), {}, None
            if region:
                merged = question_clarify.merge_region(original, region)
                return await _clarified(merged, state)
        elif kind == "metro_count":
            if picked := question_clarify.metro_reply(choice):
                return await _clarified(question_clarify.merge_metros(original, picked), state)
        elif kind == "table_cell":
            if code := dynamic_indicator.pick_option(choice, pending["clarification"]):
                trace: dict = {}
                context = pending["clarification"].get("context") or {}
                res = await dynamic_indicator.answer_choice(original, context, code, trace)
                if res is not None:
                    if not res.get("clarification"):
                        res["chart"] = charts.build(res.get("result"))
                    res.update(request_type=REPLY, question=original)
                    return res, {}, None
        elif kind == "alternative":
            answers = (pending["clarification"].get("context") or {}).get("answers") or []
            code = dynamic_indicator.pick_option(choice, pending["clarification"])
            if code is None:
                code = alternative_by_words(choice, answers)
            if code is not None:
                if 0 <= int(code) < len(answers):
                    res = copy.deepcopy(answers[int(code)])
                    res["chart"] = charts.build(res.get("result"))
                    res.update(request_type=REPLY, question=original, trace={})
                    return res, {}, None
        elif scope := question_clarify.scope_reply(choice):
            return await _movement(original, scope, user_id)
        if indicators.find_in_text(question) or re.search(
            r"몇|얼마|통계|알려|보여|안녕|취소", question
        ):
            state = None
            pending = None
        elif _gave_up_asking(pending):
            return await _after_asking(original, kind, user_id)
        else:
            return _clarification_answer(original, pending["clarification"]), {}, None

    if metros := question_clarify.metro_count(question):
        return _clarification_answer(question, metros), {}, None
    if scope := question_clarify.stated_scope(question):
        return await _movement(question, scope, user_id)
    if (
        question_clarify.VAGUE_REGION.search(question)
        or question_clarify.MOVE_COUNT.search(question)
        or question_clarify.too_many_regions(question)
    ):
        regions = await asyncio.to_thread(indicators.find_regions, question)
        if clarification := question_clarify.detect(question, regions):
            if refused := await table_guide.off_domain_early(question):
                why = "인구 통계에 없는 주제 (되묻기 전에 거절)"
                flow.add("범위 검사", refused.get("status"), why)
                refused["request_type"], refused["question"] = NEW, question
                return refused, {}, None
            return _clarification_answer(question, clarification), {}, None
    if (state or {}).get("search_session") and (
        selections
        or (
            (pending or {}).get("missing") == "table"
            and is_choice_reply(question, pending.get("options") or [])
        )
    ):
        found = await table_guide.find_tables(
            question, state["search_session"], selections, user_id
        )
        if not table_guide.waiting_choice(found):
            pending = await _with_understanding(pending)
        if computed := await _after_table_choice(pending, found):
            return computed, _chosen_sources(pending, found), None
        res = table_guide.tables_answer(found)
        res["request_type"] = REPLY
        if table_guide.waiting_choice(found) and (pending or {}).get("original_question"):
            # 한 번 더 되묻는다: 다음에 고르면 원래 질문으로 계산한다
            res["question"], res["parsed"] = pending["original_question"], pending["parsed"]
        return res, {}, None
    if pending and pending.get("missing") == "year":
        if merged := ask_followup.merge(pending["original_question"], question):
            res, sources, notice = await _new(merged, None)
            res["request_type"], res["question"] = REPLY, merged
            return res, sources, notice
    if pending and pending.get("missing") == "region":
        if picked := pick_region(question, pending.get("options") or []):
            conditions = replace_region(state["conditions"], pending.get("region"), picked)
            res = await _answer(conditions)
            res["request_type"] = REPLY
            return res, {**state["sources"], "regions": "user"}, None

    if reply := chat_reply(question):
        return _chat_answer(state, reply), {}, None
    if early := refusal.early_answer(question):
        flow.add("통계 질문 검사", early["status"], "통계 수치를 묻는 질문이 아님 (질문 이해 전)")
        if early["status"] == "chat":
            return _chat_answer(state, early["answer"]), {}, None
        early["request_type"], early["question"] = NEW, question
        return early, {}, None
    if measures := await asyncio.to_thread(qa.separate_measures, question):
        return await _separate_measures(question, measures, state, user_id)
    usable = bool(state and (state.get("conditions") or {}).get("type") not in NO_CONDITIONS)
    region_only = None
    if usable and (state.get("last") or {}).get("status") == TABLES:
        region_only = await asyncio.to_thread(region_only_changes, question, state["conditions"])
        region_only = region_only or sex_only_changes(question, state["conditions"])
        usable = region_only is not None
    if not usable and summary_request(question):
        if ((state or {}).get("last") or {}).get("answer"):
            last = state["last"]
            return _reuse(state, summary_text(last, question), None, SUMMARY), {}, None
        return _nothing_to_summarize(), {}, None
    if (
        not usable
        and ((state or {}).get("last") or {}).get("answer")
        and (shape := chart_request(question))
    ):
        # 그림만 바꾸는 말은 직전 답만 있으면 된다 (바꿀 조건이 필요 없다). 이어 갈 조건이 없는
        # 답(조건 유형 other) 뒤의 '표로 줘'도 새 질문이 아니다
        last = state["last"]
        chart, text = redraw(last.get("chart"), shape, last.get("status"), last.get("split_by"))
        return _reuse(state, text, chart, CHART), state.get("sources") or {}, None
    if (
        not usable
        and (pending or {}).get("missing") == "indicator"
        and (merged := await asyncio.to_thread(with_asked_place, question, pending["place"]))
    ):
        flow.add("지역 되묻기 답", "지역을 붙임", merged)
        res, sources, notice = await _new(merged, None)
        res["request_type"], res["question"] = REPLY, merged
        return res, sources, notice
    if not usable and (only := await asyncio.to_thread(only_regions, question)):
        flow.add("지역만 말함", "되묻기", "이어 갈 조건이 없어 볼 통계를 묻는다")
        return _ask_indicator(*only), {}, None
    if not usable:
        return await _new(question, None)

    has_talk_request = not _talk_split_inner.get() and talk_summary_words(question)
    if not has_talk_request and await asyncio.to_thread(wants_other_statistics, question):
        flow.add("후속 질문", "새 질문으로", "볼 통계를 스스로 말함 → 앞 조건을 이어받지 않음")
        return await _new(question, None)
    if (
        HOUSEHOLD_AGE_RATIO.fullmatch(question)
        or qa.housing_population_condition(question)
        or qa.birth_sex_ratio_reference(question)
        or qa.BIRTH_SEX_RATIO_WORDS.search(question)
        or (not has_talk_request and await asyncio.to_thread(complete_question, question))
        or (not has_talk_request and await asyncio.to_thread(region_list_question, question))
    ):
        return await _new(question, state)

    if (state.get("last") or {}).get("status") == "ok" and (
        aged := age_only_change(question, state["conditions"])
    ):
        res = await _answer(aged)
        res["request_type"] = CHANGE
        return res, state["sources"], None

    if switched := await asyncio.to_thread(survey_switch, question, state["conditions"]):
        res = await _answer(switched)
        res["request_type"] = CHANGE
        return res, state["sources"], None

    has_last = bool((state.get("last") or {}).get("answer"))
    view = chart_request(question) if has_last else None
    delta = None
    by_sex = await asyncio.to_thread(sex_view_changes, question, state) if has_last else None
    if by_sex:
        view = None  # 그림만 바꿀 수 없다: 남녀로 나눠 다시 계산한다
    elif has_last and (asked := await asyncio.to_thread(sex_split_question, question, state)):
        # 새 질문으로 둔다: 성별이 있는 통계표는 새 질문만 찾는다 (ungrounded)
        flow.add("후속 질문", "새 질문으로", asked)
        res, sources, notice = await _new(asked, state)
        res["question"] = asked
        return res, sources, notice
    if has_last and view is None and has_talk_request:
        # 대화 정리 말이 있으면 LLM 이 요청 목록으로 나눈다: 정리만이면 정리, 정리 + 새
        # 질문이면 둘 다 (정규식은 어순이 섞인 말을 놓친다). LLM 이 실패하면 규칙대로
        split_trace: dict = {}
        reqs = await split_talk(question, split_trace)
        flow.add(
            "후속 질문",
            "정리 말 나누기",
            str((split_trace.get("talk_split") or {}).get("requests")),
        )
        asks = [r["text"] for r in reqs or [] if r["kind"] == "question"]
        wants = reqs is not None and any(r["kind"] == "summary" for r in reqs)
        whole = await asyncio.to_thread(whole_talk_summary_request, question, state.get("answered"))
        if reqs is None or not asks:
            # 정리만인지는 규칙을 따른다: LLM 은 '서울 인구 전체 정리해줘'(지표 · 지역이 있는
            # 말)도 대화 정리로 읽는다. LLM 은 정리 + 질문을 나누는 데만 쓴다
            wants, asks = whole, []
        if wants and not asks:
            res, sources, notice = await _talk_summary(state, question, user_id)
            res.setdefault("trace", {}).update(split_trace)
            return res, sources, notice
        if wants and asks:
            return await _talk_and_ask(state, question, reqs, selections, user_id, split_trace)
    if has_last and view is None and await asyncio.to_thread(detail_request, question):
        last = state["last"]
        return _reuse(state, last["answer"], last.get("chart"), DETAIL), state["sources"], None
    if has_last and view is None and await asyncio.to_thread(source_request, question):
        if text := source_text(state["last"]):
            return _reuse(state, text, None, SOURCE), state["sources"], None
    if view is None and await asyncio.to_thread(table_question, question):
        return await _find_tables(question, state, user_id)
    asked_why = has_last and view is None and await asyncio.to_thread(why_request, question)
    if asked_why and state["last"].get("summary"):
        text = f"{NO_CAUSE}\n{answer_summary.text(state['last']['summary'])}"
        return _reuse(state, text, state["last"].get("chart"), SUMMARY), state["sources"], None
    if (
        view is None
        and get_settings().follow_restate
        and not (has_last and summary_request(question))
    ):
        # 이어 묻기 LLM 복원: 아래 코드 규칙(비율 후속 · 구별로 · 지역만 · 구성비 · 사람 수)
        # 과 변경 추출(FOLLOW_SYSTEM) 대신 LLM이 완전한 질문으로 복원하고 새 질문 경로로 간다.
        # 복원을 쓸 수 없으면(None) 아래 기존 경로로 이어 간다.
        # 3-a(FOLLOW_SURE_RULES): 오판이 없던 규칙이 잡는 말은 복원 없이 아래 규칙으로 간다
        rule = await _sure_rule(state, question) if get_settings().follow_sure_rules else None
        if rule:
            flow.add("이어 묻기 판단", "규칙", f"{rule} 규칙이 잡음 → LLM 복원 건너뜀")
        elif (restated := await _restated(state, question, user_id)) is not None:
            return restated
    if view is None and (asked := await asyncio.to_thread(ratio_followup, question, state)):
        flow.add("비율 후속 질문", "새 질문으로", asked)
        res, sources, notice = await _new(
            asked, state, scoped_age_ratio=bool(state["conditions"].get("ages"))
        )
        res["request_type"], res["question"] = CHANGE, asked
        return res, sources, notice
    if view is None and not (has_last and summary_request(question)):
        trace: dict = {}
        reverse_birth_ratio = qa.BIRTH_RATIO_OPPOSITE.get(state["conditions"].get("indicator"))
        if reverse_birth_ratio and BIRTH_RATIO_REVERSE_REPLY.fullmatch(question):
            delta = _change({"indicator": reverse_birth_ratio, "sex": "계"})
        elif reverse_birth_ratio and (reply := BIRTH_RATIO_COUNT_REPLY.fullmatch(question)):
            delta = _change({"birth_ratio_base": qa.birth_ratio_count(reply["count"])})
        elif by_sex:
            delta = _change(by_sex)
            flow.add("후속 질문", "남녀로 나눔", str(by_sex))
        elif year_reply := YEAR_ONLY_REPLY.fullmatch(question):
            delta = _change({"year": int(year_reply[1])})
            flow.add("후속 질문", "연도 변경", f"{year_reply[1]}년")
        elif latest := latest_changes(question, state["conditions"]):
            delta = {"request_type": CHANGE, "changes": latest, "chart": None, "unclear": None}
            flow.add("후속 질문", "최신 자료로", "자료 마지막 해")
        elif months := month_reply(question):
            delta = _change(months)
            flow.add("후속 질문", "달 변경", str(months))
        elif period_length_reply(question) or recent_trend_reply(question, state["conditions"]):
            # 기간 길이는 아래 recent_years가 읽어 '자료 마지막 해까지 N년'으로 바꾼다
            delta = _change({})
            flow.add("후속 질문", "기간 길이 변경", f"{recent_years(question)}년")
        elif order := order_changes(question, state["conditions"]):
            delta = _change(order)
            flow.add("후속 질문", "순위 순서 변경", "낮은 순" if order["ascending"] else "높은 순")
        elif scope := await asyncio.to_thread(rank_scope_changes, question, state["conditions"]):
            delta = _change(scope)
            flow.add("후속 질문", "목록 범위", scope.get("within") or scope.get("sido"))
        elif ages := await asyncio.to_thread(age_only_changes, question, state["conditions"]):
            delta = _change(ages)
            label = ", ".join(indicators.age_label(band) for band in ages["ages"])
            flow.add("후속 질문", "연령 변경", label)
        elif composition_request(question):
            delta = parse_delta('{"request_type": "change", "changes": {"type": "composition"}}')
        elif split := await asyncio.to_thread(region_split_changes, question, state["conditions"]):
            delta = _change(split)
        elif region_only := region_only or await asyncio.to_thread(
            region_only_changes, question, state["conditions"]
        ):
            delta = _change(region_only)
        else:
            # 차트 말과 조건이 섞인 말은 조건 부분만 변경 추출에 준다. 섞인 채로 주면 HCX가
            # '그림 바꾸기'로 읽어 조건을 버리거나('남성만 막대로') 새 질문으로 읽는다.
            # 그림 모양은 아래에서 다시 계산한 답에 코드가 붙인다
            asked = condition_part(question) if chart_shape(question) else question
            delta = await extract(state, asked, trace)
            if delta["request_type"] == REPORT and await asyncio.to_thread(
                asks_new_numbers, question, state.get("answered")
            ):
                flow.add("후속 질문", "report 아님", "지표 · 연도를 말함 → 새 통계를 묻는 말")
                delta["request_type"] = NEW
            if delta["request_type"] == REPORT and has_last:
                flow.add("후속 질문", REPORT, "지금까지의 답을 묶어 달라는 말")
                return await _talk_summary(state, question, user_id)
            if (
                delta["request_type"] == CHANGE
                and "indicator" not in delta["changes"]
                and await asyncio.to_thread(asks_other_people, question, state["conditions"])
            ):
                delta["request_type"] = NEW
            now = state["conditions"].get("indicator") or ""
            if (
                delta["request_type"] == CHANGE
                and delta["changes"].get("indicator") in (None, now)
                and dynamic_indicator.one_of_joined(question, now)
            ):
                # '통근·통학 인구' 뒤의 '서울 통근하는 사람 수': 앞 지표의 지역만 바꾼 것이 아니다
                flow.add("후속 질문", NEW, "앞 지표가 합친 둘 중 하나만 물음")
                delta["request_type"] = NEW
            if delta["unclear"] and await asyncio.to_thread(
                names_other_statistics, question, state["conditions"]
            ):
                flow.add("후속 질문", NEW, "앞 답에 없는 통계를 스스로 말함")
                delta.update(request_type=NEW, unclear=None)
            if delta["request_type"] == CHANGE and asks_new_view(question, delta["changes"]):
                # '시도별 출생아 수 순위는?': 지표와 보는 방식(순위 · 추이 …)을 함께 말했는데 변경
                # 추출이 유형을 놓쳤다. 앞 조건에 지표만 바꿔 넣으면 앞 질문의 모양(값 · 묶음)으로
                # 답한다: 새 질문으로 읽고 지역 · 기간만 이어받는다
                flow.add("후속 질문", NEW, "지표와 보는 방식을 함께 말함 → 새 질문")
                delta["request_type"] = NEW
            if (
                delta["request_type"] == CHANGE
                and (delta.get("changes") or {}).get("sex") in ("남", "여")
                and says_both_sexes(question)
            ):
                # '남녀'를 한 성별로 적었다: 남녀로 나눠 다시 계산한다
                rest = {k: v for k, v in delta["changes"].items() if k != "sex"}
                delta["changes"] = {**rest, "split_sex": True}
            changes = delta.get("changes") or {}
            if (
                delta["request_type"] == CHANGE
                and (changes.get("type") or state["conditions"].get("type")) == "rank"
                and (low := qa.said_order(question)) is not None
                and changes.get("ascending") is not low
            ):
                # 새 질문처럼 순서는 질문 말로 정한다: 변경 추출이 순서를 빼면 앞 질문의 순서가
                # 남는다 ('하위 3곳' 뒤 '상위 5곳은?')
                delta["changes"] = {**changes, "ascending": low}
                flow.add("후속 질문", "순위 순서", "낮은 순" if low else "높은 순")
            if delta["request_type"] == CHANGE:
                changes = delta.get("changes") or {}
                if (split := sex_split_changes(question, changes)) is not None:
                    delta["changes"] = changes = split
                    flow.add("후속 질문", "남녀 나눠 보기", "남 · 여를 따로")
                if (
                    added := await asyncio.to_thread(
                        compare_region_changes, question, state["conditions"], changes
                    )
                ) is not None:
                    delta["changes"] = changes = added
                    flow.add("후속 질문", "비교 지역 더함", ", ".join(added["regions"]["value"]))
                if (aged := age_indicator_changes(question, changes)) is not None:
                    delta["changes"] = changes = aged
                    label = ", ".join(indicators.age_label(band) for band in aged["ages"])
                    flow.add("후속 질문", "연령 지표를 인구 + 연령으로", label)
                if (pointed := pointed_region_changes(question, state, changes)) is not None:
                    delta["changes"] = changes = pointed
                    flow.add(
                        "후속 질문", "앞 답의 1위 지역", ", ".join(pointed["regions"]["value"])
                    )
                if (period := out_of_range_period(changes, state)) is not changes:
                    delta["changes"] = period
                    flow.add("후속 질문", "범위 밖 뒤 기간", f"{period['year']}년 한 해")
        recent = None
        if delta["request_type"] != NEW and not names_indicator(question, {}):
            anchor = next((r for r in timeref.find(question) if r["kind"] == "span_until"), None)
            recent = recent_years(question) if not anchor else None
            year = follow_year(question, state["conditions"]) if not (anchor or recent) else None
            if anchor or recent or year:
                changes = {
                    k: v
                    for k, v in (delta.get("changes") or {}).items()
                    if k not in ("year", "start_year", "end_year")
                }
                if anchor:
                    period = timeref.period(anchor, date.today())
                    changes.update(start_year=period["start"], end_year=period["end"])
                    if changes.get("type") in ("value", "compare"):
                        changes["type"] = "trend"
                elif year:
                    changes["year"] = year
                delta.update(request_type=CHANGE, unclear=None, changes=changes)
            if not (anchor or recent) and (months := qa.months_asked(question)):
                # 변경 추출 칸에는 달이 없다: 새 질문처럼 코드가 읽은 달을 바꾼다 ('부산 12월은?')
                delta["changes"] = {**(delta.get("changes") or {}), "months_each": months}
        elif delta["request_type"] == CHANGE and (months := qa.months_asked(question)):
            # 지표와 달을 함께 말한 이어 묻기 ('출생아 수 3월은?'): 지표는 변경 추출이, 달은 코드가
            delta["changes"] = {**(delta.get("changes") or {}), "months_each": months}
        if delta["unclear"]:
            return _unclear(state, delta["unclear"]), state["sources"], None
        if delta["request_type"] == SUMMARY and delta["changes"]:
            delta["request_type"] = CHANGE
        if delta["request_type"] == CHANGE:
            delta["changes"] = await asyncio.to_thread(
                unit_scope_changes, delta["changes"], state["conditions"], question
            )
            conditions, changed = apply_changes(state["conditions"], delta["changes"])
            if recent:
                conditions, changed = with_recent(conditions, changed, recent)
            if changed:
                res = None
                sources = {**state["sources"], **{k: "user" for k in changed if k in LABELS}}
                asks = measure_questions(conditions)
                if "regions" in changed and (state.get("last") or {}).get("status") == TABLES:
                    res = await _household_age_ratio(inherited_question(conditions))
                if res is None and asks and lost_measures(conditions):
                    # 함께 다시 계산하면 그 표 지표만 빠진 답이 된다: 처음부터 지표마다 나눠 묻는다
                    res = await _measures_apart(question, asks, state, user_id)
                else:
                    if res is None:
                        gated = _dict_swap(delta.get("changes") or {}, conditions)
                        if gated:
                            # 앞 지표(표 경로)의 게이트 사유 · 근거 없음 · 표 계산 명세를 물려받으면
                            # 게이트가 돌지 않거나 앞 사유로 넘긴다: 바뀐 사전 지표로 새로 본다
                            conditions = {
                                k: v for k, v in conditions.items() if k not in PREV_ROUTE
                            }
                        if changed == {"sex"}:
                            res = await _survey_by_sex(
                                conditions, question, trace
                            ) or await _other_sex_table(conditions, trace)
                        res = res or await _answer(conditions, trace, question if gated else "")
                        if gated and (res.get("parsed") or {}).get("gate_reasons"):
                            # 변경 추출이 사전 지표로 바꿔 넣었는데 사용자의 말에 그 지표가
                            # 담지 못한 조건이 있다 ('전체 이혼 수 중 외국인 아내와 이혼한 수의
                            # 비율' → '혼인 대비 이혼 건수 비율'). 새 질문과 같은 게이트로 걸러
                            # 말 그대로 새 질문 경로로 보낸다 (11/30 D안)
                            why = " · ".join(res["parsed"]["gate_reasons"])
                            flow.add(
                                "이어 묻기 지표",
                                "사전 지표 버림",
                                f"{conditions['indicator']}: {why}"[:200],
                            )
                            return await _new(question, state)
                    status = res.get("status")
                    retry_region = (
                        status in REGION_RETRY_STATUSES
                        and "regions" in changed
                        and conditions.get("dynamic_spec")
                    )
                    retry_period = "period" in changed and status == "out_of_range"
                    if (status in table_guide.SEARCH_INSTEAD or retry_period) and asks:
                        res = await _measures_apart(question, asks, state, user_id)
                    elif status in table_guide.SEARCH_INSTEAD or retry_region or retry_period:
                        res["search_question"] = inherited_question(conditions)
                res["request_type"] = CHANGE
                # 판정 대상 고르기(judgeable)에 쓴다. apply_changes 가 따라 바꾼 것
                # (지역이 늘어 값 → 비교)은 changed 에 안 남아 앞 · 뒤 조건을 견준다
                res["changed"] = changed_for_judge(
                    state["conditions"], conditions, changed, delta.get("changes") or {}
                )
                res[CHART_READ] = delta.get("chart")  # 말한 모양은 handle 이 마지막에 붙인다
                return res, sources, None
            delta["request_type"] = NEW
        if delta["request_type"] == CHART:
            view = delta["chart"]

    if has_last and (view or (delta and delta["request_type"] == CHART)):
        last = state["last"]
        # 변경 추출이 모양을 비워 두면('그림 바꿔줘') 직전 차트의 기본 모양
        chart, text = redraw(
            last.get("chart"), view or "chart", last.get("status"), last.get("split_by")
        )
        return _reuse(state, text, chart, CHART), state["sources"], None
    if has_last and (delta is None or delta["request_type"] == SUMMARY):
        last = state["last"]
        return (
            _reuse(state, summary_text(last, question), last.get("chart"), SUMMARY),
            state["sources"],
            None,
        )

    if asked := other_subject_question(question, state["conditions"]):
        flow.add("다른 지표 후속 질문", "직전 지역 · 기간을 붙임", asked)
        res, sources, notice = await _new(asked, state, said_alone=question)
        res["follow_restated"] = asked  # 판정 · 다시 계산이 앞 대화의 지역 · 기간을 보게
        return res, sources, notice
    return await _new(question, state)


PREV_ROUTE = ("grounded", "ungrounded_by", "gate_reasons", "other_cell", "dynamic_spec")


def _dict_swap(changes: dict, conditions: dict) -> bool:
    """변경 추출이 지표를 사전 지표로 바꿨나: 사전 게이트로 사용자의 말을 다시 볼 대상"""
    name = str(changes.get("indicator") or "").strip()
    return bool(name) and indicators.spec(conditions.get("indicator") or "") is not None


# 변경 추출이 읽은 차트 모양: _turn 이 답에 남기고 handle 이 꺼내 마지막에 붙인다
CHART_READ = "_chart_read"
SHAPED_KINDS = (NEW, CHANGE)


def with_asked_shape(res: dict, question: str, read: str | None) -> str | None:
    """다시 계산한 답의 차트를 질문에서 함께 말한 모양으로 ('남자만 막대그래프로') → 못 그린 이유.
    말한 모양이 '그래프 · 차트'처럼 정해지지 않았으면 변경 추출이 읽은 모양(read)을 쓴다"""
    said = chart_shape(question)
    shape = said if said not in (None, "chart") else read or said
    if not (res.get("chart") and shape):
        return None
    res["chart"], cannot = reshape(res["chart"], shape)
    return f"{cannot}. {chart_name(res['chart'])}로 보여 드립니다." if cannot else None


def other_subject_question(question: str, conditions: dict) -> str | None:
    """'혼인도 알려줘'처럼 사전이 모르는 낱말 하나만 말한 후속 질문이면 직전 지역 · 기간을 앞에 붙인
    질문 ('2025년 서울 혼인도 알려줘'). 무엇을 물었는지(혼인 → 혼인 건수)는 질문 이해가 읽는다.
    낱말만 표 검색어로 넣으면 사전 지표('혼인 건수')를 두고 표 안내 · 칸 되묻기로 끝난다.
    낱말이 지역 이름이면('강남은?') 지역을 바꾼 말이라 붙이지 않는다"""
    if not (word := said_other_subject(question)) or names_indicator(question, {}):
        return None
    if indicators.resolve_region(word).get("status") == "ok":
        return None
    where = " ".join(conditions.get("regions") or [])
    if not where and conditions.get("type") == "rank":
        where = conditions.get("sido") or ""
    lead = " ".join(x for x in (period_text(conditions), where) if x)
    return f"{lead} {question.strip()}" if lead else None


def report_text(content: dict) -> str:
    """보고서 content(report_writer.write)를 답 글로"""
    lines = [content.get("title") or reports.DEFAULT_TITLE]
    for name, key in (("요약", "summary"), ("분석", "analysis")):
        if said := [s["text"] for s in content.get(key) or [] if s.get("text")]:
            lines += ["", name, *[f"- {t}" for t in said]]
    if limits := [x for x in content.get("limits") or [] if x]:
        lines += ["", "한계", *[f"- {x}" for x in limits]]
    lines += [f"※ {w}" for w in content.get("warnings") or []]
    return "\n".join(lines)


async def _talk_and_ask(
    state: dict,
    question: str,
    reqs: list[dict],
    selections: dict | None,
    user_id: int | None,
    split_trace: dict,
) -> tuple[dict, dict, str | None]:
    """정리 + 새 질문: 정리는 지금까지의 답으로, 질문은 그 말만 원래 후속 질문 흐름으로 계산하고
    말한 순서대로 답을 잇는다. 직전 답(state.last)은 질문의 답이 된다 (handle 의 next_state)"""
    asks = [r["text"] for r in reqs if r["kind"] == "question"]
    # 정리의 범위는 정리 말에서만 읽는다: '서울 출생아 수 구하고 지금까지 본 거 요약해줘'의
    # '서울 출생아 수'는 새 질문이지 정리할 범위가 아니다
    said = question
    for part in asks:
        said = said.replace(part, " ")
    summary_res, _, _ = await _talk_summary(state, " ".join(said.split()), user_id)
    asked = " ".join(asks)
    flow.add("후속 질문", "정리 + 질문", asked)
    token = _talk_split_inner.set(True)
    try:
        res, sources, notice = await _turn(state, asked, selections, user_id)
    finally:
        _talk_split_inner.reset(token)
    res.setdefault("trace", {}).update(split_trace)
    res["talk_summary"] = {
        "answer": summary_res.get("answer") or "",
        "first": reqs[0]["kind"],
        "request_type": summary_res.get("request_type"),
        "asked": asked,
    }
    return res, sources, notice


def next_state(state: dict | None, question: str, res: dict, sources: dict) -> dict:
    prev = state or {}
    turn_no = (prev.get("turn_no") or 0) + 1
    if (res.get("trace") or {}).get("instruction_request"):
        return {"conditions": {}, "sources": {}, **prev, "turn_no": turn_no}
    recent = [*(prev.get("recent") or []), question][-RECENT:]
    if res.get("clarification"):
        before = prev.get("pending") or {}
        again = (
            before.get("missing") == "question_clarification"
            and before.get("original_question") == res["question"]
        )
        return {
            **prev,
            "clarification_context": prev.get("clarification_context")
            or {
                "conditions": prev.get("conditions") or {},
                "sources": prev.get("sources") or {},
            },
            "conditions": {},
            "sources": {},
            "pending": {
                "missing": "question_clarification",
                "original_question": res["question"],
                "clarification": res["clarification"],
                "count": (before.get("count") or 1) + 1 if again else 1,
            },
            "recent": recent,
            "turn_no": turn_no,
        }
    if res.get("request_type") in (CHART, SUMMARY, DETAIL, SOURCE):
        last = {**prev["last"], "chart": res.get("chart") or prev["last"].get("chart")}
        return {**prev, "last": last, "recent": recent, "turn_no": turn_no}
    if res.get(ASK_INDICATOR):
        pending = {"missing": "indicator", "place": res[ASK_INDICATOR]}
        return {**prev, "pending": pending, "recent": recent, "turn_no": turn_no}
    if res.get("request_type") in (UNCLEAR, CHAT):
        return {**prev, "recent": recent, "turn_no": turn_no}
    if res.get("status") in (TABLES, *table_guide.REFUSED):
        parsed = res.get("parsed") or {}
        numeric = (
            res.get("status") == TABLES
            and res.get("request_type") in (NEW, CHANGE, REPLY)
            and parsed.get("type") not in NO_CONDITIONS
            and (parsed.get("term") or parsed.get("indicator"))
        )
        if numeric:
            parsed = asked_by_name(res.get("question") or question, parsed)
        found = res.get("tables")
        last = {
            "status": res.get("status"),
            "answer": res.get("answer") or "",
            "sources": [],
            "chart": None,
        }
        return {
            "conditions": effective(parsed, {}) if numeric else {},
            "sources": sources if numeric else {},
            "last": last,
            "history": [*(prev.get("history") or []), answer_line(last)][-HISTORY:],
            "answered": prev.get("answered") or [],
            "pending": {
                "missing": "table",
                "options": table_choice_options(found),
                "original_question": res.get("question"),
                "parsed": res.get("parsed") or {},
            }
            if table_guide.waiting_choice(found)
            else None,
            "search_session": (found or {}).get("session_id")
            or res.get("search_session")
            or prev.get("search_session"),
            "recent": recent,
            "turn_no": turn_no,
            **_kept_report_agent(prev),
        }
    asked = res.get("question") or question
    parsed = res.get("parsed") or {}
    if res.get("status") in UNCOMPUTED:
        parsed = asked_by_name(asked, parsed)
    conditions = effective(parsed, res.get("result") or {})
    if unconfirmed := conditions.pop("ungrounded_region", None):
        conditions["regions"] = [r for r in conditions.get("regions") or [] if r != unconfirmed]
        if conditions.get("sido") == unconfirmed:
            conditions.pop("sido")
    last = {
        "status": res.get("status"),
        "answer": res.get("answer") or "",
        "sources": res.get("sources") or [],
        "chart": res.get("chart"),
        "summary": res.get("summary"),
    }
    if split_by := (res.get("result") or {}).get("split_by"):
        last["split_by"] = split_by  # 그림 바꾸기 안내가 값이 여럿인 답을 알게 (redraw)
    if ranked := ranked_regions(res.get("result") or {}):
        last["ranked"] = ranked  # 순위 뒤 '거기는?'이 가리키는 1위 지역 (공동 1위면 모두)
    answered = [*(prev.get("answered") or [])]
    if entry := answered_entry(res, answer_line(last)):
        answered.append(entry)
    return {
        "conditions": conditions,
        "sources": sources,
        "last": last,
        "history": [*(prev.get("history") or []), answer_line(last)][-HISTORY:],
        "answered": answered[-HISTORY:],
        "pending": pending_of(res.get("result") or {}, asked),
        "search_session": prev.get("search_session"),
        "recent": recent,
        "turn_no": turn_no,
        **_kept_report_agent(prev),
    }


def _kept_report_agent(prev: dict) -> dict:
    """보고서 에이전트 · 제안 상태(제안했음 · 거절함 · 본 지표 · 보고서 번호)는 다음 답에도 옮긴다.
    답변 불가 · 표 안내처럼 보고서에 못 담는 답 뒤에도 남아야 거절한 제안이 다시 뜨지 않는다
    (담을 수 있는 답은 report_offer.update 가 다시 합쳐 넣는다)"""
    return {"report_agent": prev["report_agent"]} if prev.get("report_agent") else {}


async def _attach_tables(res: dict, state: dict | None, question: str, user_id: int | None) -> None:
    if res.get("tables") is not None or res.get("request_type") in (
        CHART,
        SUMMARY,
        REPORT,
        DETAIL,
        SOURCE,
        UNCLEAR,
        CHAT,
    ):
        return
    asked = res.get("question") or question
    searched = res.get("search_question") or asked
    if res.get("status") == qa.CROSS_DYNAMIC:
        if await _cross_dynamic(res, state, asked, user_id):
            return
        res["status"] = "unknown_indicator"
    if res.get("status") in table_guide.SEARCH_INSTEAD:
        sid = (state or {}).get("search_session") or table_guide.new_search_session()
        kind, trace, parsed = res.get("request_type"), res.get("trace") or {}, res.get("parsed")
        computed = await dynamic_indicator.cached_answer(searched, parsed or {}, trace)
        if computed is not None:
            await _replace_answer(res, computed, asked, sid=sid, chart="unless_clarify")
            return
        try:
            found = _keep(await table_guide.find_tables(searched, sid, None, user_id))
        except Exception:
            logger.exception("통계표 찾기 실패")
            return
        try:
            computed = await dynamic_indicator.compute_from_handoff(
                searched, parsed or {}, found, trace
            )
        except Exception:
            logger.exception("동적 지표 계산 실패")
            computed = None
        if computed is not None:
            await _replace_answer(res, computed, asked, sid=sid)
            return
        res.clear()
        try:
            pair = (
                None
                if (parsed or {}).get("scoped_age_ratio")
                else cross_indicator.detect_partial(asked, both=True)
            )
        except Exception:
            logger.exception("두 값 나누기 감지 실패")
            pair = None
        if pair is not None:
            if pair.dynamic == "both":
                two = {"parsed": {**(parsed or {}), "cross": pair.as_dict()}, "trace": trace}
                two["request_type"] = kind
                if await _cross_dynamic(two, state, asked, user_id) and two.get("status") == "ok":
                    res.update(two)
                    return
        res.update(table_guide.tables_answer(found, {"parsed": parsed or {}}))
        res["request_type"], res["question"], res["trace"] = kind, asked, trace or {}
        res["search_session"] = sid
        return
    if await _fill_asked(res, state, asked, user_id):
        return
    if ungrounded(res) and await _dynamic_instead(res, state, asked, user_id):
        return
    if _tables_first(res) and await _table_for_asked_year(res, state, asked, user_id, searched):
        return
    if searchable_after(res) and await _search_after(res, state, asked, user_id, searched):
        return
    await _attach_cards(res, asked)


def _tables_first(res: dict) -> bool:
    """사전의 연도 대안(수록 기간 전 → 첫해) · 연령 구간 대안인데 통계표에서 물은 조건을 먼저
    찾아볼 답"""
    cc = substitute.common_change(res.get("result")) or {}
    return bool(cc.get("tables_first")) and res.get("request_type") in (NEW, REPLY)


async def _table_for_asked_year(
    res: dict, state: dict | None, asked: str, user_id: int | None, searched: str | None = None
) -> bool:
    """물은 해 · 연령 구간의 값을 통계표에서 계산하면 그 답으로 바꾼다. 못 하면 사전 대안을 그대로
    둔다 (통계표 목록 안내로 바꾸지 않는다: 값으로 답할 수 있으면 값이 낫다)"""
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    trace = res.setdefault("trace", {})
    cc = substitute.common_change(res.get("result")) or {}
    # 응답의 parsed 에는 대안이 바꾼 조건이 덮여 있다: 물은 조건으로 되돌려 찾는다
    parsed = {**(res.get("parsed") or {}), **(cc.get("asked") or {})}
    try:
        found = _keep(await table_guide.find_tables(searched or asked, sid, None, user_id))
        computed = await dynamic_indicator.compute_from_handoff(
            searched or asked, parsed, found, trace
        )
    except Exception:
        logger.exception("대안 답변 전 통계표 찾기 · 계산 실패 → 대안 그대로")
        return False
    if not computed or computed.get("status") != "ok" or computed.get("clarification"):
        flow.add("대안 답변", "표 먼저", f"{cc.get('from')} 값을 통계표에서 못 냄 → 대안 그대로")
        return False
    if other := _other_dictionary_indicator(parsed.get("indicator"), computed):
        # 물은 해 · 연령의 값이라도 다른 지표를 센 칸이면 답이 아니다 ('출생아 수' ↔ '인구 수')
        flow.add("대안 답변", "표 먼저", f"통계표 값이 다른 지표({other}) → 대안 그대로")
        return False
    flow.add("대안 답변", "표 먼저", f"{cc.get('from')} 값이 있는 통계표로 답함 (대안 버림)")
    trace["replaced"] = {
        "indicator": parsed.get("indicator"),
        "answer": lead(res.get("answer") or ""),
        "by": "tables_first",
        "reason": "changed_condition",
    }
    await _replace_answer(res, computed, asked, sid=sid)
    return True


def searchable_after(res: dict) -> bool:
    result = res.get("result") or {}
    kind, status = res.get("request_type"), res.get("status")
    if result.get("final"):
        return False
    if status == "out_of_range" and (res.get("parsed") or {}).get("year") == date.today().year:
        return False
    if (
        kind == CHANGE
        and res.get("search_question")
        and (
            status == "out_of_range"
            or (status in REGION_RETRY_STATUSES and (res.get("parsed") or {}).get("dynamic_spec"))
        )
    ):
        return True
    if status == "unknown_region" and kind in (NEW, REPLY) and _asks_town(res):
        # 지역 목록에 없는 읍면동이다: 읍면동 표가 있을 수 있어 거절 전에 통계표 찾기까지 간다
        return True
    return (
        status in table_guide.SEARCH_AFTER
        and kind in (NEW, REPLY)
        and not (result.get("suggestion") or {}).get("status") == "ok"
    )


TOWN_NAME = re.compile(r"^[가-힣0-9]{1,8}(?:읍|면|동|가)$")


def _asks_town(res: dict) -> bool:
    """질문의 지역이 읍면동 이름 꼴인가 ('조치원읍' · '역삼1동')"""
    regions = (res.get("parsed") or {}).get("regions") or []
    return any(TOWN_NAME.match(str(r).split()[-1]) for r in regions if r)


def _year_found_elsewhere(res: dict, found: dict, asked: str = "") -> str | None:
    result = res.get("result") or {}
    if res.get("status") != "out_of_range" or found.get("status") not in ("ok", "partial_match"):
        return None
    targets = (found.get("handoff") or {}).get("targets") or []
    if len(targets) != 1:
        return None
    picked = next(
        (
            c
            for c in targets[0].get("candidates") or []
            if (c.get("review") or {}).get("match") in ("exact", "partial")
        ),
        None,
    )
    if not picked or (picked.get("checks") or {}).get("year") is not True:
        return None
    if asked and dynamic_indicator.other_population(asked, picked.get("tbl_id") or ""):
        # 그해가 있어도 집계 대상이 다른 조사의 표다 (외국인주민 수 ↔ 인구총조사 외국인):
        # '그해 자료는 아래 표에 있다'고 하지 않고 기간 밖 안내를 둔다
        return None
    name = (res.get("parsed") or {}).get("indicator") or result.get("indicator")
    span = result.get("available_years") or []
    asked = result.get("asked_year")
    when = f"{asked}년 자료는" if isinstance(asked, int) else "질문한 기간의 자료는"
    if not name or len(span) != 2:
        return f"{when} 아래 통계표에 있습니다."
    have = f"기본 통계의 {name} 자료는 {span[0]}~{span[1]}년만 있지만"
    return f"{have}, {when} 아래 통계표에 있습니다."


def _other_dictionary_indicator(asked: str | None, computed: dict) -> str | None:
    """통계표로 계산한 답의 이름이 물은 사전 지표와 다른 사전 지표를 가리키면 그 이름.
    이름이 사전에 없으면(표의 칸 이름) 다르다고 볼 근거가 없어 None"""
    want = indicators.canonical_name(asked or "")
    got = str((computed.get("result") or {}).get("indicator") or "")
    named = {name for *_, name in indicators.find_in_text(got)}
    if not want or not named or want in named:
        return None
    return ", ".join(sorted(named))


async def _search_after(
    res: dict, state: dict | None, asked: str, user_id: int | None, searched: str | None = None
) -> bool:
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    trace = res.setdefault("trace", {})
    parsed = res.get("parsed") or {}
    try:
        found = _keep(await table_guide.find_tables(searched or asked, sid, None, user_id))
        computed = await dynamic_indicator.compute_from_handoff(
            searched or asked, parsed, found, trace
        )
        pairs = parsed.get("pairs") or []
        if (
            parsed.get("aggregate") == "sum"
            and len(pairs) > 1
            and (computed or {}).get("status") == "ok"
            and (computed.get("result") or {}).get("pairs") != pairs
        ):
            computed = None
    except Exception:
        logger.exception("사전에 자료가 없는 지표의 통계표 찾기 · 계산 실패")
        return False
    trace["search_after"] = {
        "status": res.get("status"),
        "found": found.get("status"),
        "computed": (computed or {}).get("status"),
    }
    if computed is None or (computed.get("status") != "ok" and not computed.get("clarification")):
        recs = found.get("recommendations") or []
        if (head := _year_found_elsewhere(res, found, searched or asked)) is not None:
            trace["replaced"] = {
                "indicator": parsed.get("indicator"),
                "answer": lead(res.get("answer") or ""),
                "by": TABLES,
                "reason": res.get("status"),
            }
            tables = table_guide.tables_answer(found, {"parsed": parsed})
            _swap_answer(res, tables, asked, sid=sid, trace=trace)
            res["answer"] = f"{head}\n{res['answer']}"
            return True
        if found.get("status") in ("ok", "partial_match") and recs:
            res["tables"] = {"status": "ok", "recommendations": recs}
            res["search_session"] = sid
            return True
        return False
    trace["replaced"] = {
        "indicator": parsed.get("indicator"),
        "answer": lead(res.get("answer") or ""),
        "by": computed.get("status"),
        "reason": res.get("status"),
    }
    await _replace_answer(
        res, computed, asked, sid=sid, chart="unless_clarify", cards="unless_clarify"
    )
    return True


CROSS_KINDS = ("value", "trend", "compare", "rank")


def _side_question(parsed: dict, phrase: str, kind: str) -> str:
    regions = parsed.get("regions") or []
    year, y0, y1 = parsed.get("year"), parsed.get("start_year"), parsed.get("end_year")
    if kind == "trend":
        when = f"{y0}년부터 {y1}년까지" if y0 and y1 else (f"{y0}년부터" if y0 else "최근")
        return " ".join(filter(None, [when, *regions[:1], phrase, "추이"]))
    when = f"{year}년" if year else ""
    if kind == "rank":
        return " ".join(filter(None, [when, f"{parsed.get('level') or '시도'}별", phrase]))
    if kind == "compare":
        return " ".join(filter(None, [when, *regions, phrase, "비교"]))
    return " ".join(filter(None, [when, *regions[:1], phrase]))


async def _dynamic_side(
    phrase: str, parsed: dict, kind: str, sid: str, user_id: int | None, trace: dict
) -> dict | None:
    sub_q = _side_question(parsed, phrase, kind)
    sub_parsed = {
        **multi_indicator.without_unsaid_age(parsed, phrase),
        "type": kind,
        "cross": None,
        "indicators": None,
        "indicator": phrase,
        "term": phrase,
        "grounded": False,
        "dynamic_spec": None,
        "top": None if kind == "rank" else parsed.get("top"),
    }
    step = {"phrase": phrase, "question": sub_q}
    trace.setdefault("cross_sides", []).append(step)
    flow.add("사전에 없는 쪽 계산", "시작", f"'{phrase}'를 따로 물은 질문으로 ({sub_q})")
    try:
        part = await dynamic_indicator.cached_answer(sub_q, sub_parsed, trace)
        if part is None:
            found = await table_guide.find_tables(sub_q, sid, None, user_id)
            part = await dynamic_indicator.compute_from_handoff(sub_q, sub_parsed, found, trace)
    except Exception:
        logger.exception("두 값 나누기: 사전에 없는 쪽 계산 실패 (%s)", phrase)
        return None
    got = (part or {}).get("result") or {}
    step["status"] = (part or {}).get("status")
    if step["status"] != "ok" or (part or {}).get("clarification"):
        return None
    if (got.get("unit") or "") not in cross_indicator.COUNT_UNITS:
        step["skip"] = f"건수 · 인원이 아닌 값 ({got.get('unit')})"
        return None
    return {**got, "indicator": phrase}


SAME_TABLE_FILLER = {"사람", "수", "명", "출신", "국적", "국적자", "온"}
SAME_TABLE_OPTIONS_MAX = 50


def _leftover_words(phrase: str) -> list[str]:
    if dynamic_indicator.MOVE_CONTEXT.search(phrase):
        phrase = dynamic_indicator.SCHOOL_GOING.sub("통학", phrase)
    words = [w for w in phrase.split() if len(w) >= 2 and w not in SAME_TABLE_FILLER]
    return [dynamic_indicator.table_words(w) for w in words]


def _cell_options(tbl_id: str) -> dict[str, list[str]]:
    dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
    return {
        d.name: list(d.codes.values())[:SAME_TABLE_OPTIONS_MAX] for d in dims if d.no != region_dim
    }


async def _same_table_side(
    phrase: str, known: str, parsed: dict, kind: str, trace: dict, table: str | None = None
) -> dict | None:
    if table:
        tables = [table]
    else:
        spec = indicators.spec(known)
        if not spec or spec.get("method") != "lookup":
            return None
        tables = [src["table"] for src in spec.get("sources") or []]
    sub_q = _side_question(parsed, phrase, kind)
    sub_parsed = {
        **multi_indicator.without_unsaid_age(parsed, phrase),
        "type": kind,
        "indicator": phrase,
        "term": phrase,
        "dynamic_spec": None,
    }
    if kind == "rank":
        sub_parsed["top"] = None
    items = _leftover_words(phrase)
    for tbl_id in tables:
        step: dict = {"dynamic": []}
        report: dict = {}
        slots = {"conditions": {"items": items}, "report": report}
        record = {"phrase": phrase, "same_table": tbl_id}
        try:
            part, _ = await dynamic_indicator._try(tbl_id, None, sub_q, sub_parsed, step, {}, slots)
        except Exception:
            logger.exception("두 값 나누기: 같은 표에서 찾기 실패 (%s)", tbl_id)
            continue
        got = (part or {}).get("result") or {}
        tried = step["dynamic"][-1] if step["dynamic"] else {}
        why = tried.get("skip")
        unit = got.get("unit") or None
        computed = (part or {}).get("status") == "ok" and not why
        if computed and (unit or "") in cross_indicator.COUNT_UNITS:
            trace.setdefault("cross_sides", []).append(
                {**record, "status": "ok", "leftover": [], "cells": report.get("cells") or [],
                 "why": None, "unit": unit, "options": {}}
            )  # fmt: skip
            cells = report.get("cells")
            flow.add("같은 표에서 찾기", "ok", f"'{phrase}' 표={tbl_id} 칸={cells}")
            return {**got, "indicator": phrase}
        leftover = report.get("leftover") or []
        if computed:
            status, why = "not_count", f"건수 · 인원이 아닌 값 ({unit})"
        elif leftover and report.get("cells"):
            status = "uncovered"
        else:
            status = "no_cell"
        try:
            options = await run_in_threadpool(_cell_options, tbl_id)
        except Exception:
            logger.exception("두 값 나누기: 표의 칸 이름 읽기 실패 (%s)", tbl_id)
            options = {}
        trace.setdefault("cross_sides", []).append(
            {**record, "status": status, "leftover": leftover, "cells": report.get("cells") or [],
             "why": why or "질문의 말과 맞는 칸이 없음", "unit": unit, "options": options}
        )  # fmt: skip
        flow.add("같은 표에서 찾기", status, f"'{phrase}' 표={tbl_id} {why or ''}")
    return None


async def _cross_dynamic(res: dict, state: dict | None, asked: str, user_id: int | None) -> bool:
    parsed = res.get("parsed") or {}
    trace = res.setdefault("trace", {})
    c = cross_indicator.Cross(**parsed["cross"])
    kind = parsed.get("type") if parsed.get("type") in CROSS_KINDS else "value"
    if kind == "compare" and len(parsed.get("regions") or []) <= 1:
        kind = "value"
    q = {**parsed, "type": kind, "cross": None, "indicators": None}
    if kind in ("value", "trend") and not q.get("regions"):
        q["regions"] = ["전국"]
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    sides = {"num": c.num, "den": c.den}
    unknown = ["num", "den"] if c.dynamic == "both" else [c.dynamic]
    got: dict = {}
    for side in unknown:
        other = sides["den" if side == "num" else "num"]
        got[side] = await _same_table_side(sides[side], other, q, kind, trace)
        if got[side] is None:
            got[side] = await _dynamic_side(sides[side], q, kind, sid, user_id, trace)
        if got[side] is None:
            return False
        if kind == "value" and not q.get("year") and got[side].get("year"):
            q["year"] = got[side]["year"]
    for side in ("num", "den"):
        if side in got:
            continue
        known = {**q, "indicator": sides[side], "term": sides[side]}
        if kind == "rank":
            known["top"] = None
        try:
            got[side] = await run_in_threadpool(qa.compute, known)
        except Exception:
            logger.exception("두 값 나누기: 사전 쪽 계산 실패")
            return False
        if got[side].get("status") != "ok":
            return False
    c.units = {sides[s]: got[s].get("unit") for s in unknown}
    result = cross_indicator.combine_parts(c, [got["num"]], got["den"], q)
    result["cross"] = c.as_dict()
    for r in qa._leaves(result):
        if r.get("series"):
            qa._add_yearly_change(r)
            qa._add_trend_facts(r)
        r["asked"] = {**(q.get("asked") or {}), "top": q.get("top")}
    new = {
        "status": result.get("status"),
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "parsed": {**parsed, "cross": c.as_dict()},
        "result": result,
        "sources": qa.sources(result),
    }
    await _replace_answer(res, new, asked, sid=sid, chart="if_ok", cards="if_ok", trace=trace)
    return True


def _change(changes: dict) -> dict:
    """이어 묻기 규칙이 잡은 조건 변경 (차트 · 모호함 없음)"""
    return {"request_type": CHANGE, "changes": changes, "chart": None, "unclear": None}


# 갈아 끼운 답에 앞 기록을 채울 때 옮기지 않는 키: 뒤 단계(판정 고리 · 다음 턴)가 판단에 읽는다.
# 옮기면 답이 바뀔 수 있어 새 답의 것만 둔다
_DECIDING_TRACE_KEYS = frozenset(
    {
        "dynamic",
        "handoff",
        "answer_judge",
        "refusal",
        "restate",
        "instruction_request",
        "plan_cache",
        "plan_cache_candidates",
        "by",
        "repick",
        "_partial",
        "dynamic_kept",
        "search_session_id",
    }
)
# 차트 · 카드를 붙이는 때: 늘 · 되묻기가 아니면 · 값이 ok 일 때만(아니면 차트 None) · 안 붙임
Attach = Literal["always", "unless_clarify", "if_ok", "never"]


def _swap_answer(
    res: dict, new: dict, asked: str, *, sid: str | None = None, trace: dict | None = None
) -> None:
    """res 를 새 답으로 갈아 끼운다 (res 를 바꾸고 None). 질문 종류(request_type)는 그대로 둔다.
    차트 · 카드는 붙이지 않는다 (붙이려면 _replace_answer).
    sid    있으면 search_session 으로 넣는다 (다음 턴이 표 찾기를 이어받게)
    trace  주면 그 기록으로 둔다 (표 목록 답처럼 새 답에 요청 기록을 붙일 때).
           안 주면 새 답의 기록을 쓰되, 새 답에 기록이 없으면 빈 기록에서 시작한다.
    어느 쪽이든 앞 기록에만 있는 키(질문 해석 · replaced 등)는 채워 넣는다. 계산 단계가 표마다
    따로 만든 기록(sub)을 새 답이 들고 와 앞 단계 기록이 사라지던 것을 막는다.
    판단에 읽는 키(_DECIDING_TRACE_KEYS)는 채우지 않는다 (답이 바뀌지 않게)"""
    kind, before = res.get("request_type"), res.get("trace")
    res.clear()
    res.update(new)
    if trace is not None:
        res["trace"] = trace
    elif "trace" not in res and isinstance(before, dict):
        res["trace"] = {}
    after = res.get("trace")
    if isinstance(before, dict) and isinstance(after, dict) and after is not before:
        for key, value in before.items():
            if key not in _DECIDING_TRACE_KEYS:
                after.setdefault(key, value)
    res["request_type"], res["question"] = kind, asked
    if sid is not None:
        res["search_session"] = sid


async def _replace_answer(
    res: dict,
    new: dict,
    asked: str,
    *,
    sid: str | None = None,
    chart: Attach = "always",
    cards: Attach = "always",
    trace: dict | None = None,
) -> None:
    """_swap_answer 로 갈아 끼우고 차트 · 카드를 붙인다 (chart · cards 는 붙이는 때)"""
    _swap_answer(res, new, asked, sid=sid, trace=trace)

    def wanted(when: Attach) -> bool:
        if when == "unless_clarify":
            return not res.get("clarification")
        if when == "if_ok":
            return (res.get("result") or {}).get("status") == "ok"
        return when == "always"

    if wanted(chart):
        res["chart"] = charts.build(res.get("result"))
    elif chart == "if_ok":
        res["chart"] = None
    if wanted(cards):
        await _attach_cards(res, asked)


async def _attach_cards(res: dict, asked: str) -> None:
    try:
        cards = await table_guide.cards_for(asked, res.get("sources") or [])
    except Exception:
        logger.exception("통계표 카드 만들기 실패")
        cards = []
    if cards:
        res["tables"] = {"status": "ok", "recommendations": cards}


DICTIONARY_ANSWERED = (
    "ok",
    "out_of_range",
    "missing_data",
    "no_region_level",
    "region_not_in_year",
    "missing_region",
)


# 이 턴의 통계표 찾기 결과 (답 판정이 다시 계산할 때 다시 찾지 않게). handle 이 턴마다 비운다
_found_now: ContextVar[dict | None] = ContextVar("ask_found_now", default=None)


class Tried(tuple):
    """다시 계산 한 번의 결과. (답, 방법) 으로 풀어 쓸 수 있다 (again, how = tried).
    outcome  값을 못 냈을 때 그 이유 (_outcome_of: status · 되묻기). _judged 가 읽는다
    found    다시 계산이 새로 찾은 꾸러미 (replan 의 새 계획으로 찾은 것). 그 답을 다음 회차에
             고칠 때 _now_fixing 이 이 턴의 꾸러미로 삼는다 (repick 이 옛 꾸러미의 1위 표로 가지
             않게). 값을 냈을 때만 둔다"""

    outcome: dict | None
    found: dict | None

    def __new__(
        cls,
        answer: dict | None,
        how: str,
        *,
        outcome: dict | None = None,
        found: dict | None = None,
    ) -> "Tried":
        self = super().__new__(cls, (answer, how))
        self.outcome, self.found = outcome, found
        return self

    @property
    def answer(self) -> dict | None:
        return self[0]

    @property
    def how(self) -> str:
        return self[1]


def _tried(result: tuple) -> Tried:
    """행동이 돌려준 (답, 방법) 을 Tried 로 (이유 · 꾸러미 없이 돌려준 행동도 같은 모양으로)"""
    return result if isinstance(result, Tried) else Tried(*result)


# 고리 끝 경우 1 (값은 냈는데 판정이 거절, 처음 답 유지)에 붙이는 한 줄
CAUTION = "※ 이 답은 질문의 조건과 다를 수 있습니다."
NO_VALUE_ENTRY = "값 없음"  # 판정 고리에 값 없는 실패로 들어온 답 (record["entry"])
# 물은 것의 일부만 모자란 판정 이유: 처음 답을 답변 불가로 덮지 않는다 (안전장치 B)
PARTIAL_REASONS = {"기간이 다름"}


def _keep(found: dict) -> dict:
    _found_now.set(found)
    return found


# 대안 답변에서 바꾼 조건 → 그 조건 때문에 판정이 낼 이유
# 바꾼 값을 판정 글이 짚었으면 밝힌 대안으로 보는 이유 이름표 (_disclosed_change)
SHAPE_OR_TARGET = frozenset({"조건이 빠짐", "대상이 다름", "형태가 다름"})
CHANGE_REASONS = {
    "연도": {"기간이 다름"},
    "연령": {"조건이 빠짐", "대상이 다름"},
    "지역": {"조건이 빠짐", "대상이 다름"},
    # 기간 · 숫자 구간을 가장 가까운 칸으로 바꾸고 첫 줄에 밝힘 ('7년 6개월' → '7년' 칸)
    "구간": {"조건이 빠짐", "대상이 다름"},
    # 배우자를 물었는데 아내 · 남편 한쪽 표로 답하고 첫 줄에 밝힘 (dynamic_indicator._spouse_side)
    "배우자": {"조건이 빠짐", "대상이 다름"},
}


async def _each_instead(res: dict, question: str) -> dict | None:
    """거절 사유 분류가 '함께 집계한 표 없음'으로 보고 두 조건을 각각 묻는 질문을 냈으면 조건마다의
    값을 새로 계산해 나란히 보인다 (multi_indicator.each_instead). 계산하지 못하면 None"""
    picked = (res.get("trace") or {}).get("refusal_reason") or {}
    parts = picked.get("parts") or []
    if len(parts) < 2:
        return None
    answers = []
    for part in parts:
        sub, _, _ = await _new(part, None)
        answers.append((part, sub))
    trace = res.setdefault("trace", {})
    done = multi_indicator.each_instead(question, res.get("parsed") or {}, answers, trace, parts)
    if done is None:
        return None
    flow.add("함께 집계한 표 없음", "조건마다의 값", " · ".join(parts))
    return {**res, **done, "request_type": res.get("request_type"), "question": res.get("question")}


def _disclosed_change(res: dict, verdict: dict) -> bool:
    """판정 '다시'의 이유가 대안 답변에서 밝히고 바꾼 조건에 관한 것인가. 지표 여럿 · 남녀 따로로
    나눈 답은 값마다 같은 조건을 바꿨을 때 (substitute.common_change)"""
    cc = substitute.common_change(res.get("result")) or {}
    if verdict.get("reason") in CHANGE_REASONS.get(cc.get("name"), set()):
        return True
    # 이유 이름표는 다르게 붙였지만('형태가 다름') 판정 글이 바꾼 값을 짚었다 ('청주시를 물었으나
    # 충청북도 전체 값으로 답함'): 밝힌 대안에 관한 것이다
    said = f"{verdict.get('missing') or ''} {verdict.get('reason') or ''}"
    if (
        cc.get("to")
        and verdict.get("reason") in SHAPE_OR_TARGET
        and str(cc["to"]).replace("년", "") in said
    ):
        return True
    # 질문 조건보다 넓은 칸으로 답하고 밝혔다 (조정 이혼 → 재판이혼, di._mark_broader)
    if (res.get("result") or {}).get("broader") and verdict.get("reason") in {
        "조건이 빠짐",
        "대상이 다름",
    }:
        return True
    # 물은 기간의 끝이 연간 자료 뒤라 올해 월별 합 · 장래추계로 따로 채우고 첫 문장에 밝혔다
    # (qa._period_tail): 판정이 "실적 기간과 다르다"고 거는 것은 밝힌 대안이다
    filled = any(
        p.get("this_year") or p.get("projection") for p in qa._leaves(res.get("result") or {})
    )
    if filled and verdict.get("reason") in CHANGE_REASONS["연도"]:
        return True
    # 그 해에 아직 없던 지역(2010년 세종)을 빼고 있는 지역만 답하고 밝혔다: 판정이 그 지역이
    # 빠졌다 · 비교가 빠졌다고 거는 것은 밝힌 대안이다 (판정 이유에 그 지역이 나올 때만)
    said = f"{verdict.get('missing') or ''} {verdict.get('reason') or ''}"
    return any(
        str(gone.get("region") or "")[:2] in said
        for gone in (res.get("result") or {}).get("absent_regions") or []
        if gone.get("region")
    )


def _disclosed_left_out(res: dict, verdict: dict) -> bool:
    """판정 '다시'가 짚은 빠진 것이 범위 밖이라 밝히고 뺀 지표인가 (질문 분해 2단계)"""
    spans = (res.get("result") or {}).get("left_out") or []
    said = indicators._norm(f"{verdict.get('missing') or ''} {verdict.get('reason') or ''}")
    return any(indicators._norm(s) and indicators._norm(s) in said for s in spans)


def _disclosed_missed(res: dict, verdict: dict) -> bool:
    """판정 '다시'가 짚은 빠진 것이 계산하지 못했다고 답 끝에 밝힌 지표인가"""
    spans = (res.get("result") or {}).get("missed") or []
    said = indicators._norm(f"{verdict.get('missing') or ''} {verdict.get('reason') or ''}")
    return any(indicators._norm(s) and indicators._norm(s) in said for s in spans)


def judgeable(res: dict) -> bool:
    """판정할 답: 새 질문 · 되묻기에 답해 완성된 질문 · 조건을 바꾼 이어 묻기에 값으로 답한 것.
    이어 묻기는 그 말만으로는 질문 전체를 알 수 없어 앞 질문과 함께 판정한다(judge_question).
    함께 집계한 표가 없어 조건마다의 값으로 답한 대안은 판정하지 않는다 (판정은 늘 '두 조건을
    함께 가진 수가 아니다'로 건다)"""
    if (res.get("result") or {}).get("no_joint_each"):
        return False
    if not (
        res.get("status") == "ok"
        and res.get("request_type") in (NEW, REPLY, CHANGE)
        and not res.get("clarification")
        and (res.get("result") or {}).get("status") == "ok"
    ):
        return False
    if res.get("request_type") != CHANGE:
        return True
    # 이어 묻기: 지표나 묻는 방식(비교 · 순위 · 구성 …)까지 바꾼 말, 또는 복원 문장
    # (FOLLOW_RESTATE)이 있는 말만. 지역 · 연도 · 성별 · 연령만 바꾼 짧은 말('부산은?')은
    # 앞 질문의 모양을 따르면 되는데, 판정이 앞 질문의 형태를 다시 요구해 맞는 답을 걸었다
    restated = bool((res.get("trace") or {}).get("restate"))
    return restated or bool(set(res.get("changed") or ()) & JUDGED_CHANGES)


# 이어 묻기에서 판정할 만큼 질문이 바뀐 것: 지표 · 묻는 방식
JUDGED_CHANGES = frozenset(
    {"indicator", "term", "type", "top", "ascending", "by", "cross", "indicators"}
)


def changed_for_judge(before: dict, after: dict, changed: set[str], said: dict) -> list[str]:
    """이어 묻기에서 바뀐 조건 (판정 대상 고르기용). apply_changes 가 따라 바꾼 것(지역이 늘어
    값 → 비교)은 changed 에 안 남아 앞 · 뒤 조건을 직접 견준다. 다만 지역 수만 바뀌어 값 ↔ 비교가
    따라 바뀐 것('부산은?')은 묻는 방식을 바꾼 말이 아니라 뺀다. said: 변경 추출이 읽은 바뀐 것"""
    form = {k for k in JUDGED_CHANGES if after.get(k) != before.get(k)}
    if "type" in form and "type" not in said:
        n0, n1 = len(before.get("regions") or []), len(after.get("regions") or [])
        if n0 != n1 and {before.get("type"), after.get("type")} <= {"value", "compare"}:
            form.discard("type")
    return sorted(set(changed) | form)


def judge_question(res: dict, state: dict | None, question: str) -> tuple[str, str]:
    """판정에 보여 줄 질문 · 다시 계산에서 찾을 질문.
    새 질문은 둘 다 그 질문. 되묻기에서 통계표를 골랐으면 판정에 고른 것도 보인다.
    이어 묻기는 복원 문장(FOLLOW_RESTATE)이 있으면 그것, 없으면 판정에는 '앞 질문 → 이어서:
    이번 말'(우리가 이어받은 조건이 맞는지를 사용자 말로 보도록), 다시 계산의 표 찾기에는 이어받은
    조건으로 만든 질문(search_question).
    짧은 말('부산은?')로 찾으면 앞 조건을 잃는다"""
    asked = res.get("question") or question
    recent = (state or {}).get("recent") or []
    if restated := res.get("follow_restated"):
        # 다른 지표 이어 묻기('이혼은?'): 앞 대화의 지역 · 기간을 붙여 계산했다. 말만 보이면 판정이
        # "단순히 건수를 물었는데 기간 변화로 답함"으로 막는다
        return (f"{recent[-1]} → 이어서: {question}" if recent else restated), restated
    if chosen := res.get(TABLE_CHOICE):
        return f"{asked} → 이어서: {chosen}", asked
    if res.get("request_type") != CHANGE or asked != question:
        return asked, asked
    shown = f"{recent[-1]} → 이어서: {question}" if recent else question
    searched = res.get("search_question") or inherited_question(res.get("parsed") or {}) or question
    return shown, searched


def without_tables(found: dict, used: set[str], strict: bool = True) -> dict | None:
    """찾은 후보에서 이미 쓴 표를 뺀 꾸러미 (다른 표로 다시 계산할 때). 남는 후보가 없거나 지표가
    여럿인 질문이면 None. strict: 쓴 표가 후보에 없어도(뺀 것이 없어도) None — 표 경로 답은
    그 답의 표가 후보에 있어야 한다. 사전 답 · 값 없는 실패는 strict=False (사전 표는 후보에
    없을 수 있다)"""
    targets = (found.get("handoff") or {}).get("targets") or []
    if len(targets) != 1:
        return None
    cands = targets[0].get("candidates") or []
    rest = [{**c, "picked": False, "review": None} for c in cands if c.get("tbl_id") not in used]
    if not rest or (strict and len(rest) == len(cands)):
        return None
    if len(rest) == len(cands):
        return found
    out = copy.deepcopy(found)
    out["handoff"]["targets"][0]["candidates"] = rest
    return out


def _valued(res: dict) -> bool:
    return (res.get("result") or {}).get("status") == "ok"


def used_tables(res: dict) -> set[str]:
    """retable 이 뺄 표: 답에 쓴 표 · repick 이 본 표 · 사전 지표의 출처 표 ·
    (값 없는 실패면) 이미 계산해 본 후보 (검토가 다른 표를 골라 건너뛴 표는 빼지 않는다)"""
    parsed = res.get("parsed") or {}
    trace = res.get("trace") or {}
    used = {s.get("tbl_id") for s in res.get("sources") or [] if s.get("tbl_id")}
    judged = trace.get("answer_judge") or {}
    if repicked := (judged.get("repick") or {}).get("tbl_id"):
        used.add(repicked)
    used |= set(judged.get("tried_tables") or [])  # 앞 회차에 판정에 걸린 답들의 표 (_now_fixing)
    if not parsed.get("dynamic_spec"):
        spec = indicators.spec(parsed.get("indicator") or "")
        used |= {src.get("table") for src in (spec or {}).get("sources") or [] if src.get("table")}
    if not _valued(res):
        used |= {
            st.get("tbl_id")
            for st in trace.get("dynamic") or []
            if st.get("tbl_id") and st.get("skip") != dynamic_indicator.EXACT_SKIP
        }
    return {t for t in used if t}


async def _retable(
    res: dict, state: dict | None, asked: str, user_id: int | None
) -> tuple[dict | None, str]:
    """retable: 쓴 표를 빼고 다른 표로 한 번 다시 계산한 답 → (답, 방법). 못 하면 (None, 방법).
    꾸러미가 있으면 남은 후보로, 없으면 원래 질문 그대로 통계표 찾기 (검색어를 새로 쓰면 정답 표를
    덜 찾는다). retable(다음 후보) · reroute(사전 답 → 통계표 찾기로)를 합친 것 (설계 2-2 · 2-3)"""
    parsed = res.get("parsed") or {}
    via_search = bool(parsed.get("dynamic_spec"))
    if _valued(res) and not via_search and not indicators.spec(parsed.get("indicator") or ""):
        return None, "다시 계산할 방법 없음"
    sid = res.get("search_session") or (state or {}).get("search_session")
    sid = sid or table_guide.new_search_session()
    found = _found_now.get()
    how = "다음 후보 표" if found is not None else "통계표 찾기로"
    if found is None:
        found = _keep(await table_guide.find_tables(asked, sid, None, user_id))
    rest = without_tables(found, used_tables(res), strict=via_search and _valued(res))
    if rest is None:
        return None, how
    trace: dict = {}
    base = {**parsed, "dynamic_spec": None}
    computed = await dynamic_indicator.compute_from_handoff(asked, base, rest, trace)
    if not computed or computed.get("status") != "ok" or computed.get("clarification"):
        return Tried(None, how, outcome=_outcome_of(computed))
    again = dict(computed)
    again.setdefault("trace", trace)
    again["search_session"] = sid
    return again, how


def _settled_options(res: dict) -> list[dict]:
    """합계 · 첫 후보로 답하고 남긴 후보 칸 (dynamic_indicator.settled_options)"""
    return [st for st in (res.get("result") or {}).get("settled") or [] if st.get("options")]


def repick_target(res: dict, found: dict | None) -> tuple[dict, str] | None:
    """repick 이 다시 볼 표 하나 → (후보 표, 고른 이유). 없으면 None.
    표 경로    값을 낸 표. 아래 순위 표가 값을 냈으면 1위 표 (1위가 칸에서 막혔던 것)
    사전 경로  사전 지표의 출처 표 (칸은 고정하지 않고 칸 잇기 → recell 로 다시 고른다)
    값 없음    1위 후보 표
    설계: docs/agent_redesign_2026-11-26.md 2-5 '검사할 표' · 2-7"""
    parsed = res.get("parsed") or {}
    trace = res.get("trace") or {}
    sources = [s.get("tbl_id") for s in res.get("sources") or [] if s.get("tbl_id")]
    if not _valued(res):
        # 값 없는 실패: 1위 후보 표 (칸에서 막힌 표를 칸 잇기 → recell 로 다시)
        top = agent_action.picked_candidate(found)
        return (dict(top), "값 없음: 1위 후보 표") if top else None
    if parsed.get("dynamic_spec"):
        used = ((trace.get("handoff") or {}).get("used") or {}).get("tbl_id") or next(
            iter(sources), None
        )
        top = agent_action.picked_candidate(found)
        if top and used and top.get("tbl_id") != used:
            return dict(top), "아래 순위 표가 답함 → 1위 표"
        if not used:
            return None
        cands = (((found or {}).get("handoff") or {}).get("targets") or [{}])[0].get("candidates")
        cand = next((c for c in cands or [] if c.get("tbl_id") == used), None)
        return (dict(cand) if cand else {"tbl_id": used}), "값을 낸 표"
    spec = indicators.spec(parsed.get("indicator") or "")
    tables = [src.get("table") for src in (spec or {}).get("sources") or [] if src.get("table")]
    tbl = next((t for t in sources if t in tables), None) or next(iter(tables), None)
    if not tbl:
        return None
    return {"tbl_id": tbl}, "사전 지표의 출처 표"


def wrong_cells(res: dict, tbl_id: str) -> str | None:
    """틀렸다고 판정된 답이 그 표에서 쓴 칸 (계산 기록의 cells). 사전 답이면 None"""
    steps = (res.get("trace") or {}).get("dynamic") or []
    return next(
        (
            st["cells"]
            for st in reversed(steps)
            if st.get("tbl_id") == tbl_id and st.get("cells") and st.get("status") == "ok"
        ),
        None,
    )


# 칸만 바꿔서는 못 만드는 지적 (나누기 · 더하기 · 견주기 · 빼기가 필요): repick 하지 않는다.
# 그 말이 칸 이름에도 있으면(예: '출생성비' 칸) 계산이 아니라 그 칸을 가리킨 것으로 본다
CALC_ASKED = re.compile(
    r"비율|비중|배수|성비|차이|격차|비교|견주|합산|합계를|더해|더하|나누|나눠|빼고|빼야|제외|"
    r"중에서만|증감|변화량|상승폭|감소분"
)
_UNIT_TAIL = re.compile(r"\s*\([^)]*\)\s*$")


def _used_codes(res: dict, tbl_id: str, dims: list) -> set[tuple[int, str]]:
    """틀렸다고 판정된 답이 그 표에서 쓴 칸 (분류 번호, 코드).
    표 경로는 계산 기록의 칸 이름으로, 사전 답은 사전 지표의 출처 항목(item_id)으로"""
    out: set[tuple[int, str]] = set()
    wrong = wrong_cells(res, tbl_id) or ""
    spec = indicators.spec((res.get("parsed") or {}).get("indicator") or "")
    items = {
        str(src.get("item_id"))
        for src in (spec or {}).get("sources") or []
        if src.get("table") == tbl_id and src.get("item_id")
    }
    for d in dims:
        for code, name in d.codes.items():
            if (wrong and name and name in wrong) or code in items:
                out.add((d.no, code))
    return out


def _fix_cells(res: dict, tbl_id: str, missing: str) -> list[str]:
    """판정이 빠졌다고 본 말이 닿는 그 표의 칸 이름 (합계 · 지역 제외). 아래는 근거로 치지 않는다:
      앞 답이 쓴 칸     지적이 틀린 칸을 말한 것 ('남자 조건만 반영됨', '무국적자 수로 답함')
      지표 이름 같은 칸  주제어에 닿은 것 ('조사망률을 사용함')
      칸이 하나뿐인 분류 다시 고를 칸이 없다 ('혼인' 항목 하나짜리 표)
    표 이름은 보지 않는다: 여러 항목을 나열한 표 이름(출생아수 · 출생성비 …)이 맞는 칸까지 가린다"""
    dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
    used = _used_codes(res, tbl_id, dims)
    topic = indicators._norm((res.get("parsed") or {}).get("indicator") or "")
    by_no = {d.no: d for d in dims}
    out = []
    for no, codes in dynamic_indicator._text_hits(missing, dims, {region_dim}).items():
        for code in codes:
            name = by_no[no].codes[code]
            n = indicators._norm(_UNIT_TAIL.sub("", name))
            if (no, code) in used or not n or len(by_no[no].codes) == 1:
                continue  # 칸이 하나뿐인 분류는 다시 고를 칸이 없다 (계산 기록에도 안 남는다)
            if topic and (n in topic or topic in n):
                continue
            out.append(name)
    return out


def repick_blocked(res: dict, verdict: dict) -> str | None:
    """repick 을 아예 하지 않을 답 → 이유. 여러 지표 · 복합 답은 표 하나로 다시 계산하면 나머지
    지표가 사라진다. 계산이 필요한 지적은 칸만 바꿔서 고칠 수 없다 (칸 이름에 그 말이 있으면 예외는
    repick_cells 가 본다)"""
    parsed = res.get("parsed") or {}
    if (
        (res.get("result") or {}).get("split_by") == "indicator"
        or parsed.get("composite")
        or len(parsed.get("indicators") or []) > 1
    ):
        return "여러 지표 · 복합 답"
    return None


def _check_table(res: dict, entry: dict, found: dict | None, asked: str, hits: list[str]):
    """다시 볼 표 하나를 검사 (table_check). 질문 조건은 꾸러미의 해석을 칸 잇기에 넘긴다"""
    parsed = res.get("parsed") or {}
    u = ((found or {}).get("handoff") or {}).get("understanding") or {}
    q = parsed
    if u:
        with contextlib.suppress(Exception):
            q, _ = dynamic_indicator.to_parsed(u, parsed, question=asked)
    slots = {
        "conditions": u.get("conditions") or {},
        "topic": u.get("topic"),
        "table_words": [entry.get("tbl_nm"), entry.get("target")],
        **dynamic_indicator.table_scope(entry, u.get("conditions") or {}),
    }
    dims, _, _ = dynamic_indicator.schema(entry["tbl_id"])
    used = _used_codes(res, entry["tbl_id"], dims)
    return table_check.check(entry["tbl_id"], asked, q, slots, used, hits)


async def repick_cells(
    res: dict, verdict: dict, found: dict | None, asked: str | None = None
) -> dict:
    """행동 고르기의 근거: 다시 볼 표를 검사(table_check)해 칸을 다시 고르면 고칠 수 있나
    → {"cells", "fits", "blocked", "tbl_id", "by", "check", "hits"}.
      cells   검사의 differs · cells_exist, 또는 판정 지적이 칸에 닿음(앞 답 칸 · 주제어 빼고),
              또는 아래 순위 표가 답했고 1위가 칸에서 막힘
      fits    값 종류 · 주제가 맞음 ('대상이 다름'일 때 repick 조건). 판정 지적이 그 표의 칸에
              닿으면 주제는 맞다고 본다
      blocked 여러 지표 · 복합 답, 또는 계산이 필요한 판정 지적 → repick 안 함"""
    if why_not := repick_blocked(res, verdict):
        return {"cells": False, "fits": True, "blocked": why_not, "by": why_not}
    picked = repick_target(res, found)
    if picked is None:
        return {"cells": False, "fits": True, "blocked": None, "by": "다시 볼 표 없음"}
    entry, why = picked
    tbl_id = entry["tbl_id"]
    out: dict = {"tbl_id": tbl_id, "why": why}
    judged = str(verdict.get("reason") or "") not in agent_action.NO_VALUE
    missing = str(verdict.get("missing") or "").strip() if judged else ""
    calc = [m.group(0) for m in CALC_ASKED.finditer(missing)]
    hits: list[str] = []
    checked = None
    try:
        if missing:
            hits = await run_in_threadpool(_fix_cells, res, tbl_id, missing)
        checked = await run_in_threadpool(_check_table, res, entry, found, asked or "", hits)
    except Exception:
        logger.info("검사 못 함: 표 구조 없음 %s", tbl_id)
    out["hits"] = hits[:5]
    if checked is not None:
        out["check"] = checked.as_trace()
    if calc and not any(word in indicators._norm(h) for word in calc for h in hits):
        return {**out, "cells": False, "fits": True, "blocked": f"계산이 필요한 지적 ({calc[0]})"}
    # 주제: 질문의 일상어('애 많이 낳는')가 칸에 글자로 안 닿아도, 판정 지적이 그 표의 칸을
    # 가리키면(합계출산율) 표는 맞다고 본다
    fits = checked is None or (checked.kind_ok and (checked.topic_ok or bool(hits)))
    if checked is not None and checked.cells:
        by = "검사: 앞 답과 다른 칸으로 이어짐" if checked.differs else "검사: 고를 칸이 있음"
        return {**out, "cells": True, "fits": fits, "blocked": None, "by": by}
    if hits:
        return {**out, "cells": True, "fits": fits, "blocked": None, "by": "판정 지적이 칸에 닿음"}
    if why.startswith("아래 순위") and agent_action.failed_at_cell(res.get("trace")):
        return {**out, "cells": True, "fits": fits, "blocked": None, "by": "1위 표가 칸에서 막힘"}
    return {**out, "cells": False, "fits": fits, "blocked": None, "by": "고칠 칸을 못 찾음"}


async def _repick_compute(
    res: dict, verdict: dict, asked: str, llm_ok: bool = True
) -> tuple[dict | None, str]:
    """repick: 표는 맞는데 칸이 틀린 답을 같은 표에서 칸만 다시 골라 계산한 답 → (답, 방법).
    칸 잇기 → (판정 지적을 넘긴) recell 순서. recell 은 replan 의 LLM 한도와 따로 센다
    (llm_ok=False 는 시험 · 끄기용). 칸 잇기가 되묻기만 남기면 그 되묻기를 결과로 남긴다.
    다시 고르지 못하면 (None, 방법) → _retry 가 대체 행동으로 간다.
    기록: res["trace"]["answer_judge"]["repick"] (표 · 고른 이유 · 앞 칸 · 칸 잇기 · recell)
    설계: docs/agent_redesign_2026-11-26.md 2-2 · 2-7"""
    if _settled_options(res):
        # 합계 · 첫 후보로 답하고 후보를 남긴 답: 후보를 하나씩 넣어 판정이 고른다
        again, how = await _repick_candidates(res, asked)
        if again is not None:
            return again, how
    how = "같은 표에서 칸 다시"
    record = res.setdefault("trace", {}).setdefault("answer_judge", {})
    found = _found_now.get()
    picked = repick_target(res, found)
    if picked is None:
        record["repick"] = {"skip": "다시 볼 표 없음"}
        return None, how
    entry, why = picked
    if not entry.get("tbl_nm"):
        with contextlib.suppress(Exception):
            entry["tbl_nm"] = (await run_in_threadpool(lookup._table, entry["tbl_id"]))["tbl_nm"]
    wrong = wrong_cells(res, entry["tbl_id"])
    hint = {"reason": verdict.get("reason"), "missing": verdict.get("missing"), "wrong": wrong}
    log: dict = {"tbl_id": entry["tbl_id"], "why": why, "wrong": wrong}
    record["repick"] = log
    flow.add("다시 계산", "repick", f"{entry['tbl_id']} ({why})")
    parsed = res.get("parsed") or {}
    base = {**parsed, "dynamic_spec": None}
    # 사전 답은 꾸러미가 없을 수 있다: 해석은 비워 두고 질문 · parsed 로만 잇는다
    usable = found if (found or {}).get("handoff") else {"handoff": {"understanding": {}}}
    trace: dict = {}
    computed = await dynamic_indicator.compute_from_handoff(
        asked,
        base,
        usable,
        trace,
        repick={
            "entry": entry,
            "hint": hint,
            "llm": llm_ok,
            "same": lambda result: same_number(res.get("result"), result),
        },
    )
    log.update(trace.get("repick") or {})
    log["llm"] = bool((log.get("recell_log") or {}).get("recell"))
    if not computed or computed.get("status") != "ok" or computed.get("clarification"):
        return Tried(None, how, outcome=_outcome_of(computed))
    again = dict(computed)
    again.setdefault("trace", trace)
    sid = res.get("search_session") or (found or {}).get("search_session")
    again["search_session"] = sid or table_guide.new_search_session()
    return again, how


async def _repick_candidates(res: dict, asked: str) -> tuple[dict | None, str]:
    """합계로 둔 분류의 후보 칸을 하나씩 강제로 넣어 다시 계산하고, 답 판정을 통과하는 첫 답을
    돌려준다 (사용자에게 묻는 대신 판정이 고른다). 없으면 (None, 방법).
    repick 의 첫 단계: 후보를 남긴 답(settled)만. 없거나 모두 걸리면 _repick_compute 가 칸 잇기 →
    recell 로 간다"""
    how = "후보 칸 다시"
    result = res.get("result") or {}
    settled = [st for st in result.get("settled") or [] if st.get("options")]
    tbl_id = result.get("tbl_id") or next(
        (s.get("tbl_id") for s in res.get("sources") or [] if s.get("tbl_id")), None
    )
    if not settled or not tbl_id:
        return None, how
    parsed = {**(res.get("parsed") or {}), "dynamic_spec": None}
    org_id = None
    for t in ((_found_now.get() or {}).get("handoff") or {}).get("targets") or []:
        for c in t.get("candidates") or []:
            if c.get("tbl_id") == tbl_id:
                org_id = c.get("org_id")
    st = settled[0]
    tried: list[dict] = []
    res.setdefault("trace", {}).setdefault("answer_judge", {})["repick_candidates"] = tried
    for code, name in st["options"]:
        if code == st.get("chosen"):
            continue
        trace: dict = {"dynamic": []}
        try:
            again, _ask = await dynamic_indicator._try(
                tbl_id, org_id, asked, parsed, trace, {int(st["dim_no"]): code}
            )
        except Exception:
            logger.exception("후보 칸 다시 계산 실패: %s %s", tbl_id, code)
            again = None
        if not again or again.get("status") != "ok" or again.get("clarification"):
            tried.append({"cell": name, "status": (again or {}).get("status") or "못 함"})
            continue
        shown = ((res.get("trace") or {}).get("answer_judge") or {}).get("shown") or asked
        verdict = await answer_judge.verdict(shown, again.get("parsed"), again.get("result"))
        tried.append({"cell": name, "status": "ok", "verdict": (verdict or {}).get("verdict")})
        if verdict and verdict["verdict"] == "ok":
            again = dict(again)
            again.setdefault("trace", trace)
            again["_prejudged"] = verdict
            flow.add("후보 칸", name, "판정 통과")
            return again, f"{how} ({name})"
    shown = " · ".join(f"{t['cell']}: {t.get('verdict') or t['status']}" for t in tried)
    flow.add("후보 칸", "없음", shown[:160])
    return None, how


async def _replan_compute(
    res: dict, verdict: dict, asked: str, user_id: int | None
) -> tuple[dict | None, str]:
    """replan: 처음 계획 + 판정의 지적으로 계산 계획을 다시 세워(Gemma 1회) 그 계획으로 표를 찾고
    계산한 답 → (답, 방법). 새 계획을 못 세웠거나 계산하지 못하면 (None, 방법).
    이유는 res["trace"]["answer_judge"]["replan"] 에 남는다 (agent/replan.py)"""
    parsed = res.get("parsed") or {}
    found = _found_now.get()
    first = replan.first_plan_of(found, parsed)
    record = res.setdefault("trace", {}).setdefault("answer_judge", {})
    tried = list(
        dict.fromkeys(
            [s.get("tbl_id") for s in res.get("sources") or [] if s.get("tbl_id")]
            + list(record.get("tried_tables") or [])  # 앞 회차에 걸린 답들의 표도 해 본 표
        )
    )
    new_plan = await replan.call(asked, first, verdict, parsed, tried, record)
    how = "계획 다시"
    if new_plan is None:
        return None, how
    if (new_plan.get("combine") or {}).get("op") == replan.NOT_COMPUTABLE:
        # 공표되지 않고 만들 수도 없는 값: 숫자를 만들지 않고 답변 불가 사유로 (설계서 B-1 예외)
        if (found or {}).get("status") == "out_of_scope" and found.get("answer"):
            # 이 질문의 통계표 찾기가 이미 '제공 범위 밖'으로 판정했다: 그 사유가 맞는 사유다.
            # 계획 다시의 '공표되지 않는 값'으로 덮지 않는다
            return _out_of_scope_answer(res, found, new_plan.get("changed") or ""), how
        return _refusal_answer(res, replan.REFUSAL_CODE, new_plan.get("changed") or ""), how
    sid = table_guide.new_search_session()  # 새 계획은 새 질문처럼 찾는다 (되묻기 상태를 잇지 않음)
    found2 = await table_guide.find_tables(asked, sid, None, user_id, plan=new_plan)
    trace: dict = {}
    base = replan.apply_to_parsed(new_plan, {**parsed, "dynamic_spec": None}, asked)
    computed = None
    if base.get("rank_axis") and base["rank_axis"] != parsed.get("rank_axis"):
        # 지역이 아닌 분류의 순위(rank axis): 사전 지표의 표에서 (_dynamic_instead와 같은 길).
        # 원래 해석에 축('나라')이 있었어도 재계획이 다른 축('국적')을 적었으면 그 축으로
        computed = await _axis_rank(asked, base, trace)
    targets = (found2.get("handoff") or {}).get("targets") or []
    live = [i for i in new_plan.get("indicators") or [] if i.get("scope") != "out"]
    if computed is None and len(live) == 1 and not targets and live[0].get("dict"):
        # 표 찾기가 후보를 못 냈어도(꾸러미 비어 있음) 계획이 사전 지표를 적었으면 사전으로 계산한다
        targets = [{"span": live[0].get("span"), "dict": live[0]["dict"], "candidates": []}]
    if computed is None and len(live) == 1 and len(targets) == 1:
        # 지표 하나: 사전에 있으면 사전으로(sido · aggregate · months 같은 해석 칸을 qa 가 읽는다),
        # 없으면 표로. compute_from_handoff 의 지표 하나 길은 표로만 가서 사전 지표의 시도 안 순위를
        # 놓쳤다. 지표 하나짜리 꾸러미(single)에는 계획의 dict · span 이 없어 여기서 붙인다
        target = {**targets[0], "span": live[0].get("span"), "dict": live[0].get("dict")}
        computed, sub = await multi_indicator._one(asked, base, found2, target)
        trace["dynamic"] = sub.get("dynamic") or []
        trace["by"] = sub.get("by")
    if computed is None:
        computed = await dynamic_indicator.compute_from_handoff(asked, base, found2, trace)
    if not computed or computed.get("status") != "ok" or computed.get("clarification"):
        record["replan"]["computed"] = {
            "via": trace.get("by") or ("handoff" if targets else "none"),
            "targets": len(targets),
            "indicator": base.get("indicator"),
            "status": (computed or {}).get("status"),
            "reason": str((computed or {}).get("reason") or (computed or {}).get("answer") or "")[
                :160
            ],
            "clarification": bool((computed or {}).get("clarification")),
            "dynamic": [d.get("skip") or d.get("reason") for d in trace.get("dynamic") or []][-3:],
        }
        return Tried(None, how, outcome=_outcome_of(computed))
    again = dict(computed)
    again.setdefault("trace", trace)
    again["search_session"] = sid
    # 꾸러미는 값을 냈을 때만 (같은 회 대체 행동이 이 꾸러미를 잇지 않게)
    return Tried(again, how, found=found2)


def _outcome_of(computed: dict | None) -> dict:
    """다시 계산이 값을 못 낸 결과의 요약: 실패 사유 코드와, 되묻기였으면 그 답 전체"""
    if not computed:
        return {"status": None, "clarification": None}
    return {
        "status": computed.get("status"),
        "clarification": computed if computed.get("clarification") else None,
    }


def _loop_end(res: dict, record: dict, how: str, asked_back: dict | None, asked: str) -> None:
    """고리가 답을 바꾸지 못하고 끝났을 때(give_up · timeout) 처음 답을 어떻게 낼지:
      경우 3  다시 계산이 되묻기를 냈다           → 그 되묻기를 전달
      경우 2  어느 시도도 대신 낼 값을 못 냈다    → 답변 불가 (마지막 실패 사유, 없으면
                                                 partial_match)
      경우 1  값은 냈는데 그 값도 판정에 걸렸다   → 처음 답 그대로 + 주의 한 줄 (판정이 맞는
                                                 답을 걸 수도 있어 지우지 않는다)
    시도가 하나도 없었으면(첫 행동이 give_up) 경우 1처럼 둔다. 예외로 끝난 고리는 부르지 않는다.
    (#292 의 '거부된 값은 답변 불가'는 받지 않음 — 11/30 세진: 안전장치 B · keep_first 유지)"""
    attempts = record.get("attempts") or []
    real = [a for a in attempts if a.get("how") not in (None, "give_up", "timeout")]
    if record.get("keep_first"):
        asked_back, real = None, []  # 되묻기 · 답변 불가로 바꾸지 않고 아래 '처음 답 + 주의'로
    if record.get("entry") == NO_VALUE_ENTRY and asked_back is None:
        # 값 없는 실패로 들어왔다: 처음 답(통계표 안내 · 사유)을 그대로 낸다. 주의 문구 · 다른
        # 답변 불가로 바꾸지 않는다
        record["end"] = {"how": how, "case": "처음 답 그대로 (값 없음)"}
        flow.add("고리 끝", "처음 답 그대로", f"{how}: 값 없는 실패를 고치지 못함")
        return
    if asked_back is not None:
        record["end"] = {"how": how, "case": "되묻기"}
        flow.add("고리 끝", "되묻기", f"{how}: 다시 계산이 낸 되묻기를 전달")
        _swap_answer(res, asked_back, asked)
        res.setdefault("trace", {})["answer_judge"] = record
        return
    if _disclosed_missed(res, record.get("first") or {}):
        # 판정이 짚은 것은 계산하지 못했다고 이미 밝힌 지표다. 다시 계산해도 못 구했으니 답한
        # 지표의 값과 그 안내를 버리지 않는다 (Gemma 판정이 없을 때 나가는 답과 같다)
        record["end"] = {"how": how, "case": "처음 답 그대로 (밝히고 못 구한 지표)"}
        flow.add("고리 끝", "처음 답 그대로", f"{how}: 판정이 짚은 지표는 못 구했다고 밝힌 지표")
        return
    if real and not any(a.get("computed") for a in real):
        last = next((a.get("fail_status") for a in reversed(real) if a.get("fail_status")), None)
        code = last if last in refusal.TEMPLATES else "partial_match"
        record["end"] = {"how": how, "case": "답변 불가", "code": code, "last_status": last}
        flow.add(
            "고리 끝", "답변 불가",
            f"{how}: 판정이 틀렸다 했고 대신 낼 값이 없음 → {refusal.NAMES.get(code, code)}",
        )  # fmt: skip
        why = f"답 판정 뒤 다시 계산 {len(real)}회 모두 값 없음 ({how}, 마지막 {last or '-'})"
        again = _refusal_answer(res, code, why)
        _swap_answer(res, again, asked)
        res.setdefault("trace", {})["answer_judge"] = record
        return
    record["end"] = {"how": how, "case": "처음 답 + 주의"}
    flow.add("고리 끝", "처음 답 + 주의", f"{how}: 다시 한 답이 판정을 통과하지 못함")
    answer = res.get("answer") or ""
    caution = _partial_caution(record) if record.get("keep_partial") else CAUTION
    if caution not in answer:
        res["answer"] = f"{answer}\n\n{caution}".strip()


def _partial_caution(record: dict) -> str:
    """안전장치 B 로 지킨 처음 답의 주의: 무엇이 빠졌는지(판정의 missing)를 밝힌다"""
    missing = str((record.get("first") or {}).get("missing") or "").strip().rstrip(".")
    if not missing:
        return CAUTION
    return f"※ 질문과 다른 점: {missing}. 자료가 있는 범위로 답했습니다."


def _refusal_answer(res: dict, code: str, why: str) -> dict:
    """다시 계산 대신 답변 불가 사유로 끝낸 답 (refusal.TEMPLATES 의 문장, 숫자 없음)"""
    return {
        "status": code,
        "answer": refusal.TEMPLATES[code],
        "parsed": dict(res.get("parsed") or {}),
        "result": {"status": code, "refusal": code, "why": why},
        "sources": [],
        "trace": {"refusal": {"from": res.get("status"), "to": code, "why": why}},
    }


def _out_of_scope_answer(res: dict, found: dict, why: str) -> dict:
    """다시 계산 대신 통계표 찾기의 '제공 범위 밖' 답으로 끝낸 답 (그 찾기의 문장, 숫자 없음)"""
    return {
        "status": "out_of_scope",
        "answer": found["answer"],
        "parsed": dict(res.get("parsed") or {}),
        "result": {"status": "out_of_scope", "refusal": "out_of_scope", "why": why},
        "sources": [],
        "trace": {"refusal": {"from": res.get("status"), "to": "out_of_scope", "why": why}},
    }


# 다시 계산이 이것으로 끝나면 판정 없이 그 사유로 바꾼다 (설계서 4절 B-1 예외)
REFUSAL_ENDS = {*refusal.TEMPLATES, "out_of_scope"}


async def _act(
    name: str, res: dict, verdict: dict, state: dict | None, asked: str, user_id: int | None
) -> tuple[dict | None, str]:
    """행동 하나 실행 (설계 2-3: 행동마다 함수)"""
    if name == agent_action.REPICK:
        return await _repick_compute(res, verdict, asked)
    if name == agent_action.REPLAN:
        return await _replan_compute(res, verdict, asked, user_id)
    return await _retable(res, state, asked, user_id)


async def _retry(
    action,
    res: dict,
    verdict: dict,
    state: dict | None,
    asked: str,
    user_id: int | None,
    done: set[str] | None = None,
) -> Tried:
    """행동대로 한 번 다시 계산. 다시 계산하지 못하면 같은 회에 대체 행동(action.fallback)을 한다.
    done: 쓴 행동 (대체도 적는다)"""
    tried = _tried(await _act(action.name, res, verdict, state, asked, user_id))
    if tried.answer is not None or action.fallback is None:
        return tried
    how = tried.how
    flow.add("다시 계산", "대체", f"{how}: 다시 계산하지 못함 → {action.fallback}")
    if done is not None:
        done.add(action.fallback)  # 대체 행동으로 떨어졌다: 그 행동도 쓴 것으로
    first = tried.outcome or {}
    try:
        tried = _tried(await _act(action.fallback, res, verdict, state, asked, user_id))
    except Exception:
        if not first.get("clarification"):
            raise
        logger.exception("대체 계산 실패 → 먼저 찾은 되묻기 유지")
        return Tried(None, how, outcome=first)
    if tried.answer is None:
        last = tried.outcome or first
        if first.get("clarification"):
            # 앞 행동(더 좁은 것)의 되묻기를 남긴다: 대체 행동의 되묻기로 덮지 않는다
            last = {**last, "clarification": first["clarification"]}
        return Tried(None, tried.how, outcome=last)
    return tried


FROM_TABLES = "tables"


def _now_fixing(cur: dict, again: dict, record: dict, found: dict | None = None) -> dict:
    """다시 한 답(again)이 판정에 걸렸다: 다음 회차는 이 답을 고친다 (_judged 의 cur).
    지금까지 걸린 답들의 표를 record["tried_tables"] 에 모아 retable · replan 이 다시 고르지 않게
    하고, again 의 기록 칸을 같은 판정 기록으로 이어 행동들의 기록이 한곳에 남게 한다.
    replan 이 새로 찾은 꾸러미(found = Tried.found)로 낸 답이면 그 꾸러미를 이 턴의 꾸러미로
    삼는다"""
    tried = record.setdefault("tried_tables", [])
    for tbl in sorted(t for t in used_tables(cur) if t):
        if tbl not in tried:
            tried.append(tbl)
    again.setdefault("trace", {})["answer_judge"] = record
    if found is not None:
        _keep(found)
    return again


def failed_retryable(res: dict) -> str | None:
    """값 없는 실패 입구 (설계 2-8): 표 경로가 값을 못 내고 통계표 안내로 끝난 새 질문 → 실패 이유.
    refusal.finalize 가 통계표 안내를 partial_match(후보 조건 일부 ✘)로 바꾼 것도 들인다.
    되묻기 · 진짜 답변 불가(비공개 · 범위 밖 · 모집단 · 연령 구간) · 사전 경로 실패 · 여러 지표 ·
    계산을 시도하지 않은 통계표 안내는 들이지 않는다.
    꾸러미(_found_now)와 계산 기록이 있어야 한다"""
    if res.get("request_type") not in (NEW, REPLY) or res.get("clarification"):
        return None
    status = res.get("status")
    came = ((res.get("trace") or {}).get("refusal") or {}).get("from")
    if not (status == FROM_TABLES or (status == "partial_match" and came == FROM_TABLES)):
        return None
    if repick_blocked(res, {}):
        return None
    found = _found_now.get()
    if agent_action.picked_candidate(found) is None:
        return None
    steps = (res.get("trace") or {}).get("dynamic") or []
    if not steps:
        return None  # 계산을 시도하지 않은 통계표 안내 (통계표 자체를 물음 · 고정 안내 · 표 고르기)
    tried = [st for st in steps if st.get("skip") != dynamic_indicator.EXACT_SKIP]
    if status == "partial_match" or (
        tried and all(str(st.get("skip") or "").startswith("통계표 찾기 조건") for st in tried)
    ):
        return agent_action.NO_VALUE_CHECKS
    # 실패 종류로 행동을 나눈다: 칸과 무관한 실패까지 '칸 다시'로 보내면 값이 비공개 · 결측인
    # 질문에 다른 칸 값을 답으로 낼 수 있다. 종류가 없으면 칸 실패로 본다
    d = dynamic_indicator
    kinds = {st.get("skip_kind") or d.SKIP_CELLS for st in tried if st.get("skip")}
    kinds.discard(d.SKIP_CHECKS)  # 조건 ✘ 후보는 다시 볼 거리가 아니다 (다른 실패가 정한다)
    if d.SKIP_CELLS in kinds or not kinds:
        return agent_action.NO_VALUE_CELLS
    if d.SKIP_TABLE in kinds:
        return agent_action.NO_VALUE_TABLE  # 값이 없던 표가 섞여도 다른 표에는 있을 수 있다
    if d.SKIP_PLAN in kinds:
        return agent_action.NO_VALUE_PLAN
    return None  # 모두 값이 비공개 · 결측: 칸을 바꾸면 다른 값을 답하게 되니 처음 안내 그대로


def _failure_missing(res: dict) -> str:
    """값 없는 실패의 '빠진 것': 계산 기록의 실패 이유 (recell 에 판정 지적 대신 넘긴다)"""
    steps = (res.get("trace") or {}).get("dynamic") or []
    skips = [str(st["skip"]) for st in steps if st.get("skip")]
    return " · ".join(dict.fromkeys(skips))[:200]


async def _judged(res: dict, state: dict | None, question: str, user_id: int | None) -> None:
    """답 판정 (ANSWER_JUDGE=true): 이 답이 질문에 맞는지 Gemma 가 보고, 틀렸다고 보면 행동을 골라
    다시 계산한다 (값 없는 실패는 판정 없이 실패 이유로 행동을 고른다, AGENT_ON_FAILURE).
    다시 한 답이 판정을 통과하면 그 답으로 바꾼다. 통과하지 못하고 끝나면 _loop_end 가 정한다:
    다시 계산이 되묻기를 냈으면 되묻기, 어느 시도도 값을 못 냈으면 답변 불가, 값은 냈지만 판정에
    걸렸으면 처음 답 + 주의 한 줄. 이어 묻기(CHANGE)는 되묻기 · 답변 불가로 바꾸지 않고 처음 답
    + 주의 (keep_first). 값 있는 처음 답을 판정이 '기간이 다름'으로 걸었으면(안전장치 B,
    PARTIAL_REASONS) 다시 계산이 답변 불가로 끝나도 처음 답 + 빠진 부분 주의 (keep_partial).
    판정 내용은 trace["answer_judge"]"""
    judging = answer_judge.enabled()
    failure = None
    if not (judging and judgeable(res)):
        failure = failed_retryable(res) if get_settings().agent_on_failure else None
        if failure is None:
            qa.finish_understand_cache(res, None)
            await dynamic_indicator.finish_plan_cache(res, None)
            return
    shown, asked = judge_question(res, state, question)
    original = res.get("question") or question  # 응답의 question 은 사용자 말 그대로
    if failure is None:
        progress.now(progress.CHECK)
        first = await answer_judge.verdict(shown, res.get("parsed"), res.get("result"))
        if first is None:
            qa.finish_understand_cache(res, None)
            await dynamic_indicator.finish_plan_cache(res, None)
            return
        record: dict = {"first": first}
        flow.add("답 판정", first["verdict"], f"{first['reason']} · {first['missing']}")
    else:
        # 값 없는 실패 (설계 2-8): Gemma 판정 없이 코드의 실패 이유로 행동을 고른다
        first = {"verdict": "retry", "reason": failure, "missing": _failure_missing(res)}
        record = {"first": first, "entry": NO_VALUE_ENTRY}
        flow.add("값 없는 실패", failure, first["missing"] or "-")
    chosen = bool(res.get(TABLE_CHOICE))
    if res.get("request_type") == CHANGE or chosen:
        # 이어 묻기 · 고른 통계표의 답: 판정이 걸어도 처음 답을 버리지 않는다 (고친 값이 판정을
        # 통과할 때만 바꾼다)
        record["keep_first"] = True
    elif failure is None and first["verdict"] == "retry" and first.get("reason") in PARTIAL_REASONS:
        # 안전장치 B (11/30): 값이 있는 처음 답을 판정이 '기간이 다름'(물은 기간 일부만 자료가
        # 있음)으로 걸었다. 다시 계산이 답변 불가로 끝나도 처음 답을 지우지 않고, 고리 끝에 빠진
        # 부분을 밝혀 대안으로 낸다 ('2018년부터 10년간 출생아수 변화'가 replan 답변 불가로
        # 덮이던 것). 지표 · 표가 틀렸다는 이유는 지금처럼 답변 불가로 바뀔 수 있다
        record["keep_first"] = record["keep_partial"] = True
    if first["verdict"] == "retry" and _disclosed_missed(res, first):
        # 못 구했다고 밝힌 지표를 다시 찾아 본다. 다시 찾은 것이 답변 불가로 끝나도 답한 지표를
        # 버리지 않는다 (고리 끝에서 처음 답을 그대로 낸다)
        record["keep_first"] = True
    record["shown"] = shown  # 후보 칸 다시가 후보마다 같은 질문 글로 판정한다
    res.setdefault("trace", {})["answer_judge"] = record
    qa.finish_understand_cache(res, first["verdict"] == "ok" if failure is None else None)
    await dynamic_indicator.finish_plan_cache(res, first["verdict"])
    if first["verdict"] == "retry" and _disclosed_change(res, first):
        # 대안 답변: 자료가 없어 조건 하나를 바꾸고 첫 문장에 밝혔다. 판정이 그 조건을 걸면 잘못이
        # 아니라 밝힌 대안이다
        flow.add("답 판정", "대안 답변", f"판정 이유 '{first['reason']}'는 밝히고 바꾼 조건")
        record["disclosed_change"] = True
        return
    if first["verdict"] == "retry" and _disclosed_left_out(res, first):
        # 범위 밖 지표: 표를 찾지 않고 빼고 답 끝에 밝혔다. 다시 찾아도 범위 밖이다
        flow.add("답 판정", "밝히고 뺀 지표", f"판정이 짚은 '{first['missing']}'는 범위 밖")
        record["disclosed_left_out"] = True
        return
    if first["verdict"] == "refuse" and chosen:
        return _loop_end(res, record, "refuse", None, original)
    if first["verdict"] == "refuse":
        code = "out_of_scope"
        why = f"답 판정: {first.get('reason')} · {first.get('missing') or '-'}"
        flow.add("답변 불가 사유", code, why)
        refused = _refusal_answer(res, code, why)
        _swap_answer(res, refused, original)
        res.setdefault("trace", {})["answer_judge"] = record
        return
    if first["verdict"] != "retry":
        return
    # 행동 고르기 (agent_action 3-3, 코드 규칙): 판정 · 실패 이유 × 검사(table_check)로 행동을
    # 정한다. 행동 넷 repick(칸) → retable(표) → replan(계획) → give_up, 좁은 것부터.
    # 첫 행동이 실패하거나 다시 한 답도 판정에 걸리면 다음 행동으로 이어 간다.
    # 상한은 agent_action(다시 2회 · replan 1회 · repick recell 은 따로 1회)과 60초.
    # 검사는 이유가 '조건이 빠짐 · 대상이 다름 · 값 없음(칸)'일 때만 돌린다
    verdict = first
    tried = llm_tried = 0
    no_value = failure is not None
    # 사용자가 고른 통계표는 다른 표로 바꾸지 않는다 (그 표의 칸만 다시 고른다)
    done: set[str] = {agent_action.RETABLE, agent_action.REPLAN} if chosen else set()
    attempts: list[dict] = []
    record["attempts"] = attempts
    asked_back: dict | None = None  # 다시 계산이 낸 되묻기 (고리 끝 경우 3)
    # 지금 고치는 답: 처음엔 처음 답, 다시 한 답이 판정에 걸리면 그 답. 다음 행동의 검사 · 실행은
    # 이 답을 본다 (verdict 가 이 답의 판정이다). 고리가 실패로 끝나면 내는 것은 처음 답(res)이다
    cur = res
    started = time.monotonic()

    def left() -> float:
        return agent_action.MAX_SECONDS - (time.monotonic() - started)

    def timed_out():
        flow.add("다시 계산", "중단", f"{agent_action.MAX_SECONDS}초 넘음")
        return _loop_end(res, record, "timeout", asked_back, original)

    while True:
        cells, fits, blocked = False, True, False
        if verdict.get("reason") in agent_action.REPICK_REASONS and agent_action.REPICK not in done:
            try:
                async with asyncio.timeout(left()):
                    evidence = await repick_cells(cur, verdict, _found_now.get(), asked)
            except TimeoutError:
                return timed_out()
            cells, fits = bool(evidence["cells"]), bool(evidence.get("fits", True))
            blocked = bool(evidence.get("blocked"))
            if not blocked and _settled_options(cur):
                # 칸을 정하지 못해 후보를 남긴 답: 고칠 칸이 있다 (후보 칸 다시)
                cells, fits = True, True
            record.setdefault("repick_cells", []).append(evidence)
        llm_tried = int(agent_action.REPLAN in done)  # 대체로 돈 replan 도 센다
        action = agent_action.choose(
            verdict,
            tried,
            llm_tried,
            frozenset(done),
            cells=cells,
            fits=fits,
            repick_ok=not blocked,
        )
        attempt: dict = {"action": action.as_trace()}
        attempts.append(attempt)
        if len(attempts) == 1:
            record["action"] = action.as_trace()  # 첫 시도는 전처럼 action · retry · second 칸에도
        flow.add("행동 고르기", action.name, action.why)
        if action.name == agent_action.GIVE_UP:
            attempt["how"], attempt["computed"] = "give_up", False
            record.setdefault("retry", {"how": "give_up", "computed": False})
            return _loop_end(res, record, "give_up", asked_back, original)
        if left() <= 0:
            attempt["how"], attempt["computed"] = "timeout", False
            return timed_out()
        done.add(action.name)
        tried += 1
        # 행동 하나에 남은 시간만 준다: 상한 확인이 행동을 시작할 때만이면, 시작한 행동(표 여러 개를
        # 새로 불러오는 retable 등)이 몇 분을 써도 끊기지 않는다 (11/30: 한 행동이 250초)
        try:
            # 상한은 시작 전에만 보면 그 안의 일(후보 칸마다 계산 · 판정)이 상한을 넘긴다
            async with asyncio.timeout(left()):
                step = _tried(await _retry(action, cur, verdict, state, asked, user_id, done))
        except TimeoutError:
            attempt["how"], attempt["computed"] = "timeout", False
            return timed_out()
        except Exception:
            logger.exception("답 판정 뒤 다시 계산 실패")
            attempt.update(how=action.name, computed=False, error=True)
            record.setdefault("retry", {"error": True})
            flow.add("다시 계산", "실패", f"{action.name}: 예외 발생 → 다음 행동")
            continue
        again, how = step
        attempt.update(how=how, computed=again is not None)
        if again is not None:  # 버려도 무엇이었는지 · 판정이 무엇을 봤는지 남긴다
            attempt["answer"] = lead(again.get("answer") or "")[:200]
            attempt["summary"] = answer_judge.describe(again.get("result"), again.get("parsed"))
        if len(attempts) == 1:
            record["retry"] = {k: v for k, v in attempt.items() if k != "action"}
        if again is None:
            outcome = step.outcome or {}
            if outcome.get("status"):
                attempt["fail_status"] = outcome["status"]
            if outcome.get("clarification"):
                # 뒤에 성공한 답이 없으면 이 되묻기를 낸다. 먼저 나온(더 좁은 행동의) 되묻기를
                # 뒤 행동의 되묻기로 덮지 않는다
                asked_back = asked_back or outcome["clarification"]
                attempt["clarification"] = True
                flow.add("다시 계산", "되묻기", f"{how}: 되물어야 함 → 다음 행동, 없으면 전달")
                continue
            flow.add("다시 계산", "실패", f"{how}: 계산하지 못함 → 다음 행동")
            continue
        if not no_value and same_answer(cur.get("result"), again.get("result")):
            # 다른 칸 · 계획으로 다시 했는데 숫자도 출처 표도 지금 답과 같다: 판정을 다시 부르지
            # 않고 다음 행동으로. 숫자가 같아도 출처 표가 바뀌었으면 다른 답이라 아래에서 다시
            # 판정한다 (틀린 표의 답을 맞는 표에서 다시 계산한 답이 버려졌다, #297 리뷰)
            flow.add("다시 계산", "같은 답", f"{how}: 숫자가 지금 답과 같음 → 다음 행동")
            attempt["same"] = True
            continue
        if no_value and again.get("status") != "ok":
            # 값 없는 실패를 다른 답변 불가 · 값 없는 답으로 바꾸지 않는다 (처음 답이 이미 표 안내)
            flow.add("다시 계산", "실패", f"{how}: {again.get('status')} → 다음 행동")
            attempt["fail_status"] = again.get("status")
            continue
        if again.get("status") in REFUSAL_ENDS:
            if no_value or record.get("keep_first"):
                # 값 없는 실패를 다른 답변 불가로 바꾸지 않는다 (처음 답이 이미 표 안내 · 사유)
                flow.add(
                    "다시 계산", "실패", f"{how}: 답변 불가 사유 {again['status']} → 다음 행동"
                )
                attempt["fail_status"] = again["status"]
                continue
            # 다시 계산이 답변 불가 사유로 끝남: 판정 없이 그 사유로 바꾼다 (설계서 4절 B-1 예외)
            flow.add(
                "답변 불가 사유", again["status"], f"{how}: {refusal.NAMES.get(again['status'])}"
            )
            second = None
        elif no_value and not judging:
            # 판정을 끈 채 값 없는 실패를 고쳤다: 값이 없던 답을 그 값으로 바꾼다
            flow.add("다시 계산", "판정 없이 받음", f"{how}: 처음 답에 값이 없었음")
            second = None
        else:
            progress.now(progress.CHECK)
            # 후보 칸 다시(_repick_candidates)는 후보마다 판정을 이미 받았다: 다시 부르지 않는다
            second = again.pop("_prejudged", None)
            try:
                async with asyncio.timeout(left()):
                    second = second or await answer_judge.verdict(
                        shown, again.get("parsed"), again.get("result")
                    )
            except TimeoutError:
                attempt["timed_out"] = True
                await dynamic_indicator.finish_plan_cache(again, None)
                return timed_out()
            attempt["second"] = second
            if len(attempts) == 1:
                record["second"] = second
            if not second or second["verdict"] != "ok":
                await dynamic_indicator.finish_plan_cache(
                    again, second["verdict"] if second else None
                )
                why = f"{second['reason']} · {second['missing']}" if second else "판정하지 못함"
                flow.add(
                    "다시 계산", "버림", f"{how}: 다시 한 답도 판정에 걸림 ({why}) → 다음 행동"
                )
                if second and second["verdict"] == "refuse" and verdict["verdict"] != "refuse":
                    # 처음 판정은 '틀린 답'(답할 수 있는 질문)이었는데 다시 한 답을 '답할 수
                    # 없는 질문'이라 함: 질문은 그대로이니 둘 중 하나는 틀렸다. refuse 를 믿고 바로
                    # 끝내면 처음 답이 나가므로 처음 이유로 다음 행동을 고른다
                    flow.add("다시 계산", "refuse 무시", "처음 판정은 답할 수 있는 질문")
                elif second:
                    verdict = second  # 새 판정 이유로 다음 행동을 고른다
                    # 그 판정을 받은 답을 고친다
                    cur = _now_fixing(cur, again, record, step.found)
                continue
        await dynamic_indicator.finish_plan_cache(
            again, "ok" if second and second.get("verdict") == "ok" else None
        )
        record["replaced"] = {
            "indicator": (res.get("parsed") or {}).get("indicator"),
            "answer": lead(res.get("answer") or ""),
            "attempt": len(attempts),
        }
        flow.add("다시 계산", "ok", f"{how}: {lead(again.get('answer') or '')}")
        await _replace_answer(res, again, original, cards="never")
        await _attach_cards(res, asked)  # 카드는 고쳐 물은 말(asked)로, 질문은 처음 말(original)
        res.setdefault("trace", {})["answer_judge"] = record
        return


def ungrounded(res: dict) -> bool:
    parsed = res.get("parsed") or {}
    return (
        res.get("status") in DICTIONARY_ANSWERED
        and res.get("request_type") == NEW
        and parsed.get("grounded") is False
        and not parsed.get("dynamic_spec")
    )


def _monthly_scope(result: dict) -> set[tuple]:
    return {
        (tuple(r["months"]), r.get("year"), r.get("sex") or "계")
        for r in qa._leaves(result)
        if r.get("months")
    }


async def _dynamic_instead(res: dict, state: dict | None, asked: str, user_id: int | None) -> bool:
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    trace = res.get("trace") or {}
    parsed = res.get("parsed") or {}
    found = None
    if parsed.get("rank_axis") and (axis := await _axis_rank(asked, parsed, trace)):
        await _replace_answer(res, axis, asked, sid=sid)
        return True
    if parsed.get("also_asked") and res.get("status") == "ok":
        return await _with_also_asked(res, parsed, asked, sid, user_id, trace)
    try:
        computed = await dynamic_indicator.cached_answer(asked, parsed, trace)
        if computed is None:
            found = _keep(await table_guide.find_tables(asked, sid, None, user_id))
            computed = await dynamic_indicator.compute_from_handoff(asked, parsed, found, trace)
    except Exception:
        logger.exception("근거 없는 지표의 바로 계산 실패")
        return False
    if computed is None and found is None:
        return False
    handed_off = bool(parsed.get("gate_reasons"))
    if (
        res.get("status") == "ok"
        and not handed_off
        and (same := _same_dictionary_table(parsed, computed, found))
    ):
        trace["dynamic_kept"] = {"indicator": parsed.get("indicator"), "tbl_id": same}
        return False
    if res.get("status") == "ok" and same_number(res.get("result"), (computed or {}).get("result")):
        # 바로 계산이 다른 표에서 같은 값 · 단위 · 연도를 다시 냈다: 사전 답을 둔다 (이름이 깔끔하고
        # 부부 단위 같은 안내가 붙는다). 값이 다르면 바꾼다
        trace["dynamic_kept"] = {
            "indicator": parsed.get("indicator"),
            "same_value": (res.get("result") or {}).get("value"),
        }
        return False
    if _exact_over_alternative(res, computed):
        trace["dynamic_kept"] = {"indicator": parsed.get("indicator"), "kept": "exact"}
        return False
    months = _monthly_scope(res.get("result") or {})
    if (
        res.get("status") == "ok"
        and months
        and not months <= _monthly_scope((computed or {}).get("result") or {})
    ):
        trace["dynamic_kept"] = {"indicator": parsed.get("indicator"), "months": list(months)}
        return False
    if computed is None and (reason := _dictionary_kept_without_value(res, found)):
        # 다른 표가 값을 내지 못했으면 사전의 대안 답변 · 장래추계 대체 · 지표와 상관없는 거절을
        # 둔다. 근거 있는 질문에서는 그대로 나가는 답이다 (대안 답변은 사전 게이트를 건너뛰고,
        # 장래추계 대체는 searchable_after 가 표 찾기로 보내지 않는다)
        kept = {"indicator": parsed.get("indicator"), "kept": reason}
        res.setdefault("trace", trace)["dynamic_kept"] = kept
        return False
    # 바꾼 원래 답 (요청 기록·회귀 평가에서 사전 지표 답과 비교한다)
    trace["replaced"] = {
        "indicator": parsed.get("indicator"),
        "answer": lead(res.get("answer") or ""),
        "by": (computed or {}).get("status") or "tables",
    }
    if computed is not None:
        await _replace_answer(
            res, computed, asked, sid=sid, chart="unless_clarify", cards="unless_clarify"
        )
    else:
        tables = table_guide.tables_answer(found, {"parsed": parsed})
        _swap_answer(res, tables, asked, sid=sid, trace=trace)
    return True


def _exact_over_alternative(res: dict, computed: dict | None) -> bool:
    """사전 답은 물은 조건 그대로 값을 냈는데 다른 표는 조건을 바꿔서야(대안 답변) 값을 냈는가.
    그러면 사전 답을 둔다 ('중년층 인구': 사전 40~64세 값 · 표 40~59세 대안).
    물은 칸이 아닌 다른 칸의 사전 값은 물은 조건 그대로가 아니다 ('혼인 귀화자' → 귀화자 전체)"""
    return (
        res.get("status") == "ok"
        and not (res.get("parsed") or {}).get("other_cell")
        and not substitute.common_change(res.get("result"))
        and (computed or {}).get("status") == "ok"
        and bool(substitute.common_change((computed or {}).get("result")))
    )


def _dictionary_kept_without_value(res: dict, found: dict | None) -> str | None:
    """다른 표가 값을 못 냈을 때 둘 사전 답의 종류. 없으면 None (전처럼 표 결과로 바꾼다)

    - changed_condition: 그해에 없던 지역이라 연도를 바꾼 대안 답변 (그 뒤 사전 자료가 그해부터라
      한 번 더 바꿨어도)
    - suggestion: 아직 없는 해를 장래추계 값으로 대신한 답
    - 거절 status: 다른 표도 못 찾았을 때, 지표와 상관없이 참인 사유만 (그해에 없던 지역 ·
      올해보다 뒤의 해)

    지표마다 다른 까닭(사전 자료가 그해부터 · 표의 연령 구간 · 읍면동 단위)으로 바꾼 대안
    답변과 거절은 지표가 틀렸을 수 있어 바꾼다
    """
    status = res.get("status")
    result = res.get("result") or {}
    changed = result.get("changed_condition") or {}
    if status == "ok" and "region_not_in_year" in (
        changed.get("because"),
        changed.get("first_because"),
    ):
        return "changed_condition"
    if status == "out_of_range" and (result.get("suggestion") or {}).get("status") == "ok":
        return "suggestion"
    if (found or {}).get("status") not in table_guide.REFUSED:
        return None
    if status == "region_not_in_year":
        return status
    year = (res.get("parsed") or {}).get("year")
    if status == "out_of_range" and isinstance(year, int) and year > date.today().year:
        return status
    return None


async def _also_answer(
    parsed: dict, asked: str, sid: str, user_id: int | None, trace: dict
) -> tuple[dict | None, dict | None]:
    """함께 물은 지표(parsed['also_asked']) 하나만 계산한다. (계산한 답, 통계표 찾기 결과)"""
    also = parsed["also_asked"]
    question = qa.measure_question(asked, also)
    target = {"span": also, "unsaid_age": not multi_indicator.says_age(question)}
    sub = multi_indicator.target_parsed(parsed, target)
    if not target["unsaid_age"] and parsed.get("also_asked_ages"):
        sub.update(parsed["also_asked_ages"])
    computed = found = None
    try:
        computed = await dynamic_indicator.cached_answer(question, sub, trace)
        if computed is None:
            found = await table_guide.find_tables(question, sid, None, user_id)
            computed = await dynamic_indicator.compute_from_handoff(question, sub, found, trace)
    except Exception:
        logger.exception("함께 물은 지표의 바로 계산 실패: %s", also)
    trace["also_asked"] = {
        "term": also,
        "question": question,
        "by": (computed or {}).get("status") or (found or {}).get("status"),
    }
    return computed, found


async def _with_also_asked(
    res: dict, parsed: dict, asked: str, sid: str, user_id: int | None, trace: dict
) -> bool:
    also = parsed["also_asked"]
    computed, found = await _also_answer(parsed, asked, sid, user_id, trace)
    pair = [(parsed.get("indicator") or "", dict(res)), (also, computed)]
    both = (
        multi_indicator.side_by_side(asked, parsed, pair, trace)
        if _one_indicator(computed)
        else None
    )
    if both is None:
        res["answer"] = f"{res.get('answer') or ''}\n※ {_also_asked_note(also, found)}"
        res["also_missing"] = also  # 한쪽만 답함: 보고서에 담지 않는다 (figure.reportable)
        return False
    await _replace_answer(res, both, asked, sid=sid)
    return True


async def _fill_asked(res: dict, state: dict | None, asked: str, user_id: int | None) -> bool:
    """질문 분해(services/asked.py)가 센 대상 가운데 사전 답에 없는 것을 채운다 (2단계).
    범위 안인데 빠진 대상은 그 대상만 통계표로 계산해 나란히 놓고(함께 물은 지표와 같은 길),
    범위 밖 대상은 표를 찾지 않고 '제공 범위 밖'이라고 알린다 (보고서에는 담지 않는다).
    계획이 없거나 나란히 놓는 결합이 아니거나 복합 질문의 답이면 False (지금 경로).
    사전 답의 지표를 확인하지 못했으면(ungrounded) 채우지 않고 False: 통계표로 질문 전체를 다시
    계산하는 길(_dynamic_instead)이 먼저다. 미덥지 않은 답에 지표를 붙이거나 빼서 내보내지 않게.
    11/29: '1인 가구 수랑 월평균 가구 소득'이 소득을 말없이 빼고 담을 수 있는 답이 됐고,
    '출생아 수랑 난임 시술 건수'는 범위 밖 지표를 찾느라 LLM 을 13번 불렀다"""
    parsed = res.get("parsed") or {}
    if res.get("status") != "ok" or res.get("request_type") != NEW or parsed.get("composite"):
        return False
    if ungrounded(res):
        return False
    try:
        need = await asked_mod.gap(asked, parsed, res.get("result"))
    except Exception:
        logger.exception("질문 분해로 빠진 대상 찾기 실패")
        return False
    if need and need.get("same_one"):
        res.setdefault("trace", {})["asked_gap"] = need  # 이름만 다른 같은 대상으로 봤다
    if need and need.get("same"):
        # 글자 · 규칙은 다르다 했지만 뜻으로 같은 대상인지 물은 짝 (ASKED_SAME_LLM): 빠진 것이
        # 없어도 무엇을 같다 · 다르다고 봤는지 남긴다
        res.setdefault("trace", {})["asked_same"] = need["same"]
        flow.add(
            "질문 분해",
            "뜻 맞추기",
            " · ".join(
                f"'{x['span']}' {'=' if x['answered'] else '≠'} {x['answer']}" for x in need["same"]
            )[:200],
        )
    if not need or not (need["missing"] or need["out"] or need.get("extra")):
        return False
    trace = res.setdefault("trace", {})
    trace["asked_gap"] = need
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    also = parsed.get("also_asked")
    # 질문 이해가 '함께 물은 지표'로 읽은 낱말이 범위 밖 대상이면 표를 찾지 않는다
    if also and asked_mod.said(also, need["out"]):
        parsed["also_asked"] = None
    limit = max(0, get_settings().asked_fill_max)
    spans, over = need["missing"][:limit], need["missing"][limit:]
    if spans or need.get("extra"):
        await _fill_missing(res, parsed, asked, sid, user_id, trace, spans, need.get("extra") or [])
    if over:
        # 한도를 넘은 대상은 계산하지 않는다. 말없이 빠지지 않게 알린다
        trace["asked_over"] = over
        res["answer"] = f"{res.get('answer') or ''}\n※ {_over_limit_note(over, limit)}"
        res["also_missing"] = res.get("also_missing") or over[0]
    if need["out"]:
        res["answer"] = f"{res.get('answer') or ''}\n※ {asked_mod.out_note(need['out'])}"
        if isinstance(res.get("result"), dict):
            res["result"]["left_out"] = need["out"]  # 판정이 밝히고 뺀 지표로 본다
        res["also_missing"] = res.get("also_missing") or need["out"][0]
        res["reportable"] = False
        res["unreportable"] = figure.ALSO_MISSING
    said = f"빠진 대상 {need['missing']} · 범위 밖 {need['out']}"
    if need.get("extra"):
        said += f" · 묻지 않아 뺀 지표 {need['extra']}"
    flow.add("질문 분해", "채움", said[:200])
    await _attach_cards(res, asked)
    return True


async def _fill_missing(
    res: dict,
    parsed: dict,
    asked: str,
    sid: str,
    user_id: int | None,
    trace: dict,
    spans: list[str],
    drop: list[str] | None = None,
) -> None:
    """빠진 대상을 하나씩 계산해, 지금 답의 지표별 값과 함께 한 번에 나란히 놓는다.
    - 지금 답이 이미 지표마다 나눈 답이면 그 값들을 펼쳐 놓는다 (합친 답을 다시 합쳐 답 안에
      답이 들어가지 않게)
    - 묻지 않은 것이 확실한 지표(drop, asked.gap 의 extra)는 펼친 값에서 뺀다. 다 빠지면 빼지 않는다
    - 계산한 칸이 지금 답의 칸과 같으면 이름만 달랐던 같은 지표다: 다시 놓지 않는다
    - 계산하지 못한 대상은 답 끝에 알리고 보고서에 담지 않는다"""
    base = res.get("result") or {}
    if base.get("split_by") == "indicator":
        have = [
            (str(p.get("indicator") or p.get("subject") or ""), {"status": "ok", "result": p})
            for p in base.get("split") or []
            if p.get("status") == "ok"
        ]
    else:
        have = [(parsed.get("indicator") or "", dict(res))]
    drop = drop or []
    kept = [h for h in have if h[0] not in drop] if base.get("split_by") == "indicator" else have
    dropped = bool(kept) and len(kept) < len(have)
    if dropped:
        trace["asked_dropped"] = [name for name, _ in have if name in drop]
        have = kept
    cells = {multi_indicator._cell_key(r["result"]) for _, r in have}
    values: dict[tuple, list[str]] = {}
    for name, r in have:
        if v := _value_key(r.get("result") or {}):
            values.setdefault(v, []).append((r.get("result") or {}).get("indicator") or name)
    added: list[tuple[str, dict]] = []
    missed: list[tuple[str, dict | None]] = []
    for span in spans:
        computed, found = await _also_answer(
            {**parsed, "also_asked": span}, asked, sid, user_id, trace
        )
        if not _one_indicator(computed):
            missed.append((span, found))
            continue
        cell = multi_indicator._cell_key((computed or {}).get("result") or {})
        if cell and cell in cells:
            trace.setdefault("asked_same_cell", []).append(span)
            continue
        value = _value_key((computed or {}).get("result") or {})
        new_names = [span, ((computed or {}).get("result") or {}).get("indicator")]
        if value and any(not _surely_other(new_names, n) for n in values.get(value, [])):
            # 표는 달라도 같은 지역 · 같은 해의 같은 값이다: 두 번 말하지 않는다. 서로 다른 사전
            # 지표(출생아 수 5명 · 사망자 수 5명)는 숫자가 같아도 다른 값이라 둘 다 남긴다
            trace.setdefault("asked_same_value", []).append(span)
            continue
        cells.add(cell)
        if value:
            values.setdefault(value, []).append(new_names[1] or span)
        added.append((span, computed))
    both = (
        multi_indicator.side_by_side(asked, parsed, [*have, *added], trace, allow_partial=True)
        if added or dropped
        else None
    )
    if both is not None:
        await _replace_answer(res, both, asked, sid=sid)
    for span, found in missed:
        res["answer"] = f"{res.get('answer') or ''}\n※ {_also_asked_note(span, found)}"
        res["also_missing"] = res.get("also_missing") or span


def _value_key(result: dict) -> tuple | None:
    """값 하나짜리 답의 (지역, 연도, 단위, 값). 값이 하나가 아니면(추이 · 순위 · 나눈 답) None"""
    value = result.get("value")
    if isinstance(value, bool) or not isinstance(value, int | float) or result.get("series"):
        return None
    return (result.get("region"), result.get("year"), result.get("unit"), round(float(value), 4))


def _surely_other(new_names: list[str | None], answered: str | None) -> bool:
    """새로 구한 값(물은 구절 · 그 값의 지표 이름)과 이미 답한 지표가 서로 다른 사전 지표인가.
    한쪽이라도 사전 이름이 아니면(표 경로가 지은 이름 · 일상어) 모른다 → False"""
    from app.agent import plan as planner

    have = planner.dict_name(answered)
    if not have:
        return False
    return any((name := planner.dict_name(n)) and name != have for n in new_names if n)


def _over_limit_note(spans: list[str], limit: int) -> str:
    said = josa(", ".join(f"'{s}'" for s in spans), "은는")
    return (
        f"함께 물은 {said} 이번 답에 넣지 못했습니다 "
        f"(빠진 지표는 한 번에 {limit}개까지 계산합니다). 따로 물어봐 주세요."
    )


def _also_asked_note(also: str, found: dict | None) -> str:
    said = josa(f"'{also}'", "은는")
    recs = (found or {}).get("recommendations") or []
    if (found or {}).get("status") not in ("out_of_scope", None) and recs:
        where = f"'{recs[0].get('tbl_nm') or recs[0].get('tbl_id')}' 표에서 확인할 수 있습니다"
        return f"함께 물은 {said} 바로 계산하지 못했습니다 ({where})."
    return f"함께 물은 {said} 맞는 통계표를 찾지 못해 답에 넣지 못했습니다."


TABLE_CHOICE = "table_choice"  # 되묻기에서 고른 통계표로 낸 답: 고른 것을 판정에 보일 말


async def _with_understanding(pending: dict | None) -> dict | None:
    """'… 통계 있어?'처럼 표만 찾은 질문은 질문 이해를 거치지 않았다: 고른 표로 계산하도록 채운다"""
    if not (pending and pending.get("original_question")) or pending.get("parsed"):
        return pending
    try:
        parsed = await qa.understanding.understand(pending["original_question"])
    except Exception:
        logger.exception("고른 표로 계산할 질문 이해 실패")
        return pending
    return pending if parsed.get("type") == "parse_error" else {**pending, "parsed": parsed}


async def _after_table_choice(pending: dict | None, found: dict) -> dict | None:
    original = (pending or {}).get("original_question")
    parsed = (pending or {}).get("parsed")
    if not original or not parsed or table_guide.waiting_choice(found):
        return None
    trace: dict = {}
    parsed = _with_chosen_period(parsed, found)
    try:
        computed = await dynamic_indicator.compute_from_handoff(
            original, parsed, {**found, "table_chosen": True}, trace
        )
    except Exception:
        logger.exception("표를 고른 뒤 바로 계산 실패")
        return None
    if not computed or computed.get("status") != "ok":
        return None
    _keep(found)
    # 고른 표의 계산 방법이다: 원래 질문의 것으로 저장하면 다음에는 되묻지 않고 이 표로 답한다
    trace.pop("plan_cache_candidates", None)
    res = dict(computed)
    res["chart"] = charts.build(res.get("result"))
    await _attach_cards(res, original)
    res.update(request_type=REPLY, question=original, trace=trace)
    res[TABLE_CHOICE] = _table_choice_text(parsed, found)
    return res


def _chosen_period(found: dict) -> tuple[int | None, int | None, int | None]:
    """되묻기에서 고르거나 말한 연도 (시작, 끝, 최근 N년의 N). 한 해면 끝은 None"""
    cond = (found.get("parsed") or {}).get("conditions") or {}
    return cond.get("year"), cond.get("year_end"), cond.get("recent")


def _chosen_sources(pending: dict, found: dict) -> dict[str, str]:
    """되묻기에서 고른 조건은 기본값이 아니라 사용자가 말한 것이다"""
    sources = sources_of(pending["original_question"], pending["parsed"])
    if any(_chosen_period(found)):
        sources["period"] = "user"
    if ((found.get("parsed") or {}).get("conditions") or {}).get("sex"):
        sources["sex"] = "user"
    return sources


def _with_chosen_period(parsed: dict, found: dict) -> dict:
    """되묻기에서 기간('2007~2015년' · '최근 5년')을 골랐으면 마지막 해의 값 하나가 아니라 그 기간의
    추이를 본다. 순위 · 비교처럼 보는 방식을 말한 질문은 그대로 둔다"""
    start, end, recent = _chosen_period(found)
    if parsed.get("type") not in (*NO_CONDITIONS, "value"):
        return parsed
    if recent:
        return with_recent({**parsed, "type": "value"}, set(), recent)[0]
    if not (start and end):
        return parsed
    return {**parsed, "type": "trend", "year": None, "start_year": start, "end_year": end}


def _table_choice_text(parsed: dict, found: dict) -> str:
    """고른 통계표와, 되묻기에 답하며 고르거나 말한 연도"""
    recs = found.get("recommendations") or [{}]
    text = f"'{recs[0].get('tbl_nm') or '고른'}' 통계표로"
    start, end, recent = _chosen_period(found)
    if recent:
        return f"최근 {recent}년, {text}"
    if end:
        return f"{start}~{end}년, {text}"
    return f"{start}년, {text}" if start and start != parsed.get("year") else text


async def _axis_rank(asked: str, parsed: dict, trace: dict) -> dict | None:
    spec = indicators.spec(parsed.get("indicator") or "")
    if not spec or spec.get("method") != "lookup":
        return None
    q = {**parsed, "regions": parsed.get("regions") or ["전국"], "dynamic_spec": None}
    step: dict = {"dynamic": []}
    for src in spec.get("sources") or []:
        try:
            part, _ = await dynamic_indicator._try(src["table"], None, asked, q, step, {})
        except Exception:
            logger.exception("분류 순위 계산 실패 (%s)", src.get("table"))
            continue
        if (part or {}).get("status") == "ok" and part.get("answer"):
            trace["axis_rank"] = {"tbl_id": src["table"], "axis": parsed.get("rank_axis")}
            return part
    return None


def same_number(a: dict | None, b: dict | None) -> bool:
    """두 결과가 값 하나짜리이고 값 · 단위 · 연도가 같은가 (사전 답과 표 경로 답이 같은 숫자인지)"""
    if not a or not b or a.get("status") != "ok" or b.get("status") != "ok":
        return False
    va, vb = a.get("value"), b.get("value")
    if not isinstance(va, (int, float)) or not isinstance(vb, (int, float)):
        return False
    if a.get("unit") != b.get("unit") or a.get("year") != b.get("year"):
        return False
    return abs(float(va) - float(vb)) <= max(1e-9, 1e-6 * abs(float(va)))


def _numbers(result: dict | None) -> tuple | None:
    """결과의 숫자 모양: 값 하나 · 연도별 값 · 지역 순위 · 지역 비교 (단위 · 연도 포함)"""
    if not result or result.get("status") != "ok":
        return None
    head = (result.get("unit"), result.get("year"))
    if series := result.get("series"):
        return ("series", head, tuple((x.get("year"), x.get("value")) for x in series))
    if ranking := result.get("ranking"):
        return ("ranking", head, tuple((x.get("region"), x.get("value")) for x in ranking))
    if isinstance(values := result.get("values"), list) and values:
        return ("values", head, tuple((x.get("region"), x.get("value")) for x in values))
    return None


def same_numbers(a: dict | None, b: dict | None) -> bool:
    """두 결과의 숫자가 같은가: 값 하나, 연도별 값 · 순위 · 지역 비교는 숫자 줄 전체"""
    if same_number(a, b):
        return True
    na, nb = _numbers(a), _numbers(b)
    return na is not None and na == nb


def _source_tables(result: dict | None) -> frozenset:
    """결과가 값을 읽은 통계표들 (지표 · 지역마다 나눈 답은 부분마다)"""
    return frozenset(
        str(p.get("tbl_id") or p.get("source"))
        for p in answer_judge.leaves(result or {})
        if p.get("tbl_id") or p.get("source")
    )


def same_answer(a: dict | None, b: dict | None) -> bool:
    """다시 계산한 답이 지금 답과 같은 답인가: 숫자가 같고 값을 읽은 통계표도 같다"""
    return same_numbers(a, b) and _source_tables(a) == _source_tables(b)


def _one_indicator(computed: dict | None) -> bool:
    return bool(
        computed
        and computed.get("status") == "ok"
        and not computed.get("clarification")
        and (computed.get("result") or {}).get("split_by") != "indicator"
    )


def _same_dictionary_table(parsed: dict, computed: dict | None, found: dict | None) -> str | None:
    spec = indicators.spec(parsed.get("indicator") or "")
    tables = {src.get("table") for src in (spec or {}).get("sources") or []}
    if not tables:
        return None
    picked: list[str | None] = []
    if computed:
        picked += [s.get("tbl_id") for s in computed.get("sources") or []]
        context = (computed.get("clarification") or {}).get("context") or {}
        picked.append(context.get("tbl_id"))
    elif found:
        picked += [r.get("tbl_id") for r in (found.get("recommendations") or [])[:1]]
    return next((t for t in picked if t and t in tables), None)


def _attach_figure(res: dict) -> None:
    """대표 수치(figure)와 보고서에 담을 수 있는지(reportable)를 붙인다. 답은 바꾸지 않는다"""
    try:
        figs = figure.figures_of(res.get("result"), res.get("parsed")) or []
        # 지표 하나면 figure, 지표 여럿을 함께 물은 묶음이면 figures (지표마다 하나)
        res["figure"] = figs[0] if len(figs) == 1 else None
        res["figures"] = figs if len(figs) > 1 else None
        res["reportable"] = figure.reportable(res)
        res["unreportable"] = None if res["reportable"] else figure.why_not(res)
    except Exception:
        logger.exception("대표 수치 만들기 실패")
        res["figure"], res["figures"], res["reportable"] = None, None, False


def _summary(result: dict | None) -> dict | None:
    try:
        return answer_summary.build(result)
    except Exception:
        logger.exception("답변 요약 실패")
        return None


# 계산하지 못한 답: 호출 제한에 걸린 단계가 있었다면 그 때문일 수 있다
UNCOMPUTED = ("tables", "partial_match", "no_joint_table")
# 답이 정해진 뒤의 LLM 단계: 이 단계가 호출 제한에 걸려도 값을 못 낸 까닭이 아니다
# (판정은 답을 그대로 두고, 사유 문장 · 보고서는 답을 바꾸지 않는다)
AFTER_ANSWER_STAGES = ("answer_judge", "refusal_reason", "report_agent", "report_write")


async def handle(
    session_id: str | None,
    question: str,
    user_id: int | None = None,
    selections: dict | None = None,
    listed: bool = True,
    chart_view: str | None = None,
) -> dict:
    """listed=False: 지난 대화 목록에 남기지 않는다 (보고서 에이전트가 따로 조회할 때).
    chart_view: 로그인하지 않은 화면이 보낸 마지막 차트의 보기 (로그인하면 저장한 보기를 읽는다)"""
    sid = session_id or new_id()
    steps = flow.start()
    calls = llm_calls.start()
    understand_merged.start()
    prefetch.start()
    async with _lock(sid):
        state, expired = await _load(sid)
        moved = state is not None and not same_owner(state, user_id)
        if state is None and session_id:
            sid = new_id()
        if moved:
            sid, state, expired = new_id(), None, False
        if user_id is not None and state is not None:
            await _restore_chart_view(sid, state, user_id)
        elif state is not None:
            # 로그인하지 않은 대화는 보기를 저장할 곳이 없어 화면이 질문과 함께 보낸다.
            # 없으면 막대로 바꾼 뒤 '자세히 말해줘'가 처음 모양(꺾은선)으로 돌아갔다
            _show_chart_as(state, chart_view)
        # 보고서 말은 에이전트로 (보고서를 만드는 길은 여기 하나). 정리 · 요약은 _turn 에서 글로
        if listed and report_router.wants(question, state):
            standalone_stat = bool(
                report_router.STAT_REQUEST.search(question)
                and await asyncio.to_thread(indicators.find_in_text, question)
            )
            if report_router.wants(question, state, standalone_stat=standalone_stat):
                return await _agent_turn(
                    sid, state, question, user_id, steps, calls, expired, moved
                )
            if state and (agent := report_router.agent_state(state)).get("pending"):
                state = {**state, "report_agent": {**agent, "pending": None, "candidates": []}}
        _found_now.set(None)
        res, sources, notice = await _turn(state, question, selections, user_id)
        talk = res.get("talk_summary")
        asked = talk["asked"] if talk else question
        read = res.pop(CHART_READ, None)
        await _attach_tables(res, state, asked, user_id)
        await refusal.finalize(res, asked)
        if res.get("status") == "no_joint_table" and (each := await _each_instead(res, asked)):
            res, sources = each, each.get("sources") or {}
        await _judged(res, state, asked, user_id)
        if res.get("status") in UNCOMPUTED:
            computing = [c for c in calls if c.get("stage") not in AFTER_ANSWER_STAGES]
            if limited := llm_calls.last_rate_limit(computing):
                raise HcxError(
                    RATE_LIMIT_CODE,
                    "호출 제한으로 답을 내지 못함",
                    429,
                    retry_after=limited.get("retry_after"),
                )
        if res.get("request_type") in SHAPED_KINDS:
            # 함께 말한 차트 모양 ('부산 출생아 수 최근 5년 막대그래프로', '남자만 막대로').
            # 답이 _attach_tables · _judged 에서 바뀔 수 있어 마지막 답에 한 번 붙인다
            told = with_asked_shape(res, asked, read)
            notice = " ".join(filter(None, [notice, told])) or None
        progress.now(progress.WRAP_UP)
        if "summary" not in res:  # 직전 답을 다시 쓴 응답(_reuse)은 그 요약을 이미 들고 있다
            res["summary"] = _summary(res.get("result"))
        _attach_figure(res)
        if sex_not_split(res.get("parsed") or {}, res.get("result") or {}):
            word = "남자" if res["parsed"]["sex"] == "남" else "여자"
            told = f"이 지표는 성별로 나뉜 자료가 없어 {word}만 보지 못하고 전체 값으로 답했습니다."
            notice = " ".join(filter(None, [notice, told]))
        if not res.get("chart") and (reason := charts.omission_reason(res.get("result"))):
            notice = " ".join(filter(None, [notice, reason]))
        if expired:
            notice = " ".join(filter(None, ["시간이 지나 이전 조건이 초기화됐습니다.", notice]))
        if moved:
            notice = " ".join(
                filter(None, ["로그인 상태가 바뀌어 새 대화로 시작했습니다.", notice])
            )
        after = next_state(state, question, res, sources)
        after["user_id"] = user_id
        if listed:
            report_offer.update(state, res, after, user_id)
        if talk:
            parts = [talk["answer"], res.get("answer") or ""]
            if talk["first"] == "question":
                parts.reverse()
            res["answer"] = "\n\n".join(p for p in parts if p).strip()
            res["talk_summary"] = talk
        res.setdefault("question", question)
        res["session_id"] = sid
        res["applied"] = (
            []
            if res.get("status") in (TABLES, *table_guide.REFUSED)
            else applied(
                after.get("conditions") or {},
                after.get("sources") or {},
                include_regions=(res.get("result") or {}).get("status")
                not in {
                    "unknown_region",
                    "ambiguous_region",
                    "missing_region",
                    "region_not_in_year",
                },
            )
        )
        res["notice"] = notice
        first_line = (res.get("answer") or "").strip().split("\n")[0][:80]
        flow.add("최종 답", res.get("status"), f"{res.get('request_type') or ''} · {first_line}")
        res.setdefault("trace", {})["flow"] = list(steps)
        res["trace"]["llm_calls"] = list(calls)
        await _save(sid, after, res, state, question, user_id, listed)
    return res


async def _agent_turn(
    sid: str,
    state: dict | None,
    question: str,
    user_id: int | None,
    steps: list,
    calls: list,
    expired: bool,
    moved: bool,
) -> dict:
    """보고서 경로 (명세서 7장). 앞 질문의 조건은 그대로 둬서 다음 통계 질문이 이어진다"""
    from app.agent import report_agent

    progress.now(progress.REPORT)
    res = await report_agent.run(question, sid, state, user_id)
    mine = res.pop("report_agent_state")
    prev = state or {}
    turn_no = (prev.get("turn_no") or 0) + 1
    before = prev.get("report_agent") or {}
    after = {
        **prev,
        "turn_no": turn_no,
        "user_id": user_id,
        "report_agent": {**before, **mine, "last_turn": turn_no},
    }
    notes = []
    if expired:
        notes.append("시간이 지나 이전 조건이 초기화됐습니다.")
    if moved:
        notes.append("로그인 상태가 바뀌어 새 대화로 시작했습니다.")
    record = res["trace"]["report_agent"]
    flow.add(
        "보고서 에이전트",
        record["end"],
        " → ".join(str(x.get("action")) for x in record["steps"]) or "-",
    )
    res.update(
        session_id=sid, applied=[], notice=" ".join(notes) or None, figure=None, reportable=False
    )
    res["trace"]["flow"] = list(steps)
    res["trace"]["llm_calls"] = list(calls)
    await _save(sid, after, res, state, question, user_id)
    return res


def _key(session_id: str) -> str:
    return f"ask:{session_id}"


async def _load(session_id: str) -> tuple[dict | None, bool]:
    try:
        return await load(session_id, now())
    except (SQLAlchemyError, OSError):
        logger.exception("대화 상태 읽기 실패")
        return None, False


def _show_chart_as(state: dict, view: str | None) -> None:
    """직전 차트를 화면에서 고른 보기로 둔다. 그 차트로 그릴 수 없는 보기는 버린다"""
    last = state.get("last") or {}
    if view and (chart := last.get("chart")) and charts.view_fits(chart, view):
        last["chart"] = {**chart, "view": view}


async def _restore_chart_view(sid: str, state: dict, user_id: int) -> None:
    last = state.get("last") or {}
    if not last.get("chart"):
        return
    try:
        # 차트 보기는 캐시된 대화 상태와 별도로 저장되므로 원본 턴에서 읽는다.
        view = await conversations.chart_view(user_id, sid, state.get("turn_no") or 0, last)
        _show_chart_as(state, view)
    except (SQLAlchemyError, OSError):
        logger.exception("직전 차트 보기 읽기 실패")


async def _save(
    sid: str,
    after: dict,
    res: dict,
    before: dict | None,
    question: str,
    user_id,
    listed: bool = True,
) -> None:
    continuing = user_id is not None and before is not None
    try:
        async with turn_writer(sid, user_id, continuing) as conn:
            if conn is None:
                # 이어 가는 대화를 답을 만드는 사이 사용자가 지웠다. 그대로 저장하면 같은 ID로
                # 다시 생겨 지운 대화가 목록에 되살아난다
                logger.info("답을 만드는 사이 지운 대화라 저장하지 않음")
                return
            turn_no = after.get("turn_no") or 1
            turn_id = await log_turn(sid, user_id, turn_no, question, res, before, after, conn)
            last = after.get("last") or {}
            if user_id is not None and res.get("chart") and last.get("chart") is res["chart"]:
                last["chart_turn_id"] = turn_id
            await save(sid, after, conn)
            if user_id is not None and listed:  # 보고서 에이전트의 따로 조회는 목록에 남기지 않는다
                await conversations.touch(sid, user_id, question, conn)
        if user_id is not None:
            res["turn_id"] = turn_id  # 저장이 끝난 로그인 답만 보고서에 담을 수 있다
    except (SQLAlchemyError, OSError):
        STATE_CACHE.delete(sid)  # 되돌린 저장을 캐시에 남기지 않는다
        logger.exception("대화 상태 저장 실패")


@contextlib.asynccontextmanager
async def turn_writer(session_id: str, user_id: int | None, continuing: bool):
    """한 턴의 저장(상태 · 턴 기록 · 대화 목록)을 트랜잭션 하나로 → 연결, 지운 대화면 None.
    이어 가는 대화는 대화 행을 잠근다(for update). 지우기(conversations.delete)도 대화 행부터
    지우므로 둘이 겹치면 한쪽이 끝날 때까지 기다린다: 지우기가 먼저면 행이 없어 저장하지 않고,
    저장이 먼저면 지우기가 새 턴까지 함께 지운다"""
    from app.core.db import engine

    async with engine.begin() as conn:
        if continuing and not await _conversation_held(conn, session_id, user_id):
            yield None
        else:
            yield conn


async def _conversation_held(conn, session_id: str, user_id: int | None) -> bool:
    held = await conn.execute(
        text(
            "select 1 from app.conversations where session_id = :sid and user_id = :uid for update"
        ),
        {"sid": session_id, "uid": user_id},
    )
    if held.first():
        return True
    # 대화 행이 처음부터 없는 대화(첫 턴의 목록 저장이 실패함)는 상태가 남아 있으면 이어 간다.
    # 지운 대화는 상태도 함께 지워졌다
    state = await conn.execute(
        text("select 1 from app.chat_sessions where session_id = :k"), {"k": _key(session_id)}
    )
    return state.first() is not None


@contextlib.asynccontextmanager
async def _within(conn=None):
    """conn이 있으면 그 트랜잭션 안에서, 없으면 새 트랜잭션으로"""
    if conn is not None:
        yield conn
        return
    from app.core.db import engine

    async with engine.begin() as own:
        yield own


def keeps_for(state: dict) -> timedelta:
    return TURNS_FOR if state.get("user_id") is not None else SESSION_FOR


async def load(session_id: str, at: datetime) -> tuple[dict | None, bool]:
    cached = STATE_CACHE.get(session_id)
    if cached is not MISSING:
        slots, updated_at = cached
    else:
        from app.core.db import engine
        from app.services import dialog

        async with engine.begin() as conn:
            await dialog._ensure(conn)
            row = (
                await conn.execute(
                    text("select slots, updated_at from app.chat_sessions where session_id = :k"),
                    {"k": _key(session_id)},
                )
            ).first()
        if row is None or not isinstance(row.slots, dict) or "conditions" not in row.slots:
            return None, False
        slots, updated_at = row.slots, row.updated_at
        STATE_CACHE.set(session_id, (slots, updated_at))
    if at - updated_at > keeps_for(slots):
        return None, True
    return copy.deepcopy(slots), False


async def save(session_id: str, state: dict, conn=None) -> None:
    from app.services import dialog

    async with _within(conn) as conn:
        await dialog._ensure(conn)
        await conn.execute(
            text(dialog.UPSERT),
            {
                "session_id": _key(session_id),
                "status": (state.get("last") or {}).get("status"),
                "family_id": None,
                "slots": json.dumps(state, ensure_ascii=False, default=str),
                "asked": None,
                "turns": 0,
            },
        )
        await conn.execute(
            text(
                "delete from app.chat_sessions where session_id like 'ask:%' and ("
                " (slots->>'user_id' is null and updated_at < now() - interval '1 day')"
                " or updated_at < now() - make_interval(days => :days))"
            ),
            {"days": TURNS_FOR.days},
        )
    STATE_CACHE.set(session_id, (copy.deepcopy(state), now()))


async def log_turn(
    session_id: str,
    user_id: int | None,
    turn_no: int,
    question: str,
    res: dict,
    before: dict | None,
    after: dict,
    conn=None,
) -> int | None:
    """질문 하나를 app.chat_turns에 남기고 그 행의 id를 돌려준다"""
    result = res.get("result") or {}
    async with _within(conn) as conn:
        row = await conn.execute(
            text(
                "insert into app.chat_turns (session_id, user_id, turn_no, message, request_type,"
                " status, conditions_before, conditions_after, sources, tbl_id, recomputed, answer,"
                " response, flow)"
                " values (:session_id, :user_id, :turn_no, :message, :request_type, :status,"
                " cast(:before as jsonb), cast(:after as jsonb), cast(:sources as jsonb),"
                " :tbl_id, :recomputed, :answer, cast(:response as jsonb), cast(:flow as jsonb))"
                " returning id"
            ),
            {
                "session_id": session_id,
                "user_id": user_id,
                "turn_no": turn_no,
                "message": mask(question),
                "request_type": res.get("request_type"),
                "status": res.get("status"),
                "before": json.dumps(
                    redact((before or {}).get("conditions")), ensure_ascii=False, default=str
                ),
                "after": json.dumps(
                    redact(after.get("conditions")), ensure_ascii=False, default=str
                ),
                "sources": json.dumps(redact(after.get("sources")), ensure_ascii=False),
                "tbl_id": result.get("tbl_id"),
                "recomputed": not result.get("reused") and res.get("request_type") != UNCLEAR,
                "answer": mask(lead(res.get("answer") or "")),
                "response": json.dumps(
                    redact(conversations.replay(res)), ensure_ascii=False, default=str
                ),
                "flow": json.dumps(
                    redact((res.get("trace") or {}).get("flow")), ensure_ascii=False, default=str
                ),
            },
        )
        turn_id = row.scalar()
        await conn.execute(
            text("delete from app.chat_turns where created_at < :cutoff"),
            {"cutoff": now() - TURNS_FOR},
        )
    return turn_id
