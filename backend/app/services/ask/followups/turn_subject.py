"""질문에 명시된 지표와 새 주제 여부를 확인한다."""

from __future__ import annotations

import copy
import re
from typing import Any

from app.services import qa
from app.services.ask import ask_session, chart_views
from app.services.ask import conditions as ask_conditions
from app.services.ask.followups import turn_measure_changes
from app.services.ask.turns import turn_summary
from app.services.language import agegroup, timeref
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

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
        or turn_measure_changes.PEOPLE_WORDS.search(question)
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
        or any(pattern.search(word) for pattern in chart_views.CHART_WORDS.values())
        or turn_summary.NEW_VIEW.search(word)
        or ask_conditions.SEX_WORDS.search(word)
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
        and not ask_conditions.has_period(w)
        and not indicators.find_regions(w)
        and not ASKING_WORD.match(w)
        and not ASK_VERB.match(w)
        and not ask_conditions.SEX_WORDS.search(w)
    ]
    name = re.sub(r"(?:은|는)$", "", " ".join(words))
    kept = {k: v for k, v in parsed.items() if k not in ask_session.PREV_ROUTE}
    return {**kept, "indicator": "", "term": name} if name else parsed


def names_other_statistics(question: str, conditions: dict) -> bool:
    """앞 답의 지표에 없는 통계를 세는 말이나 기간과 함께 말했나
    ('통근 인구' 뒤의 '2025년 통학 인구'): 바꿀 조건을 되물을 말이 아니라 새 질문이다"""
    if says_context(question) or not (
        COUNT_ASKED.search(question) or ask_conditions.has_period(question)
    ):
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
        and ask_conditions.has_period(question)
        and ("전국" in question or indicators.find_regions(question))
    )


def _inherit_group(p: dict, prev: dict, kind: str | None) -> None:
    """묶어 부른 지역을 이어받으면 묶음도 함께: 이름이 빠지면 한 덩어리가 아니라 지역마다 답한다"""
    if not (name := prev.get("group")):
        return
    p["group"] = name
    groups = copy.deepcopy(prev.get("groups"))
    if kind in ("compare", "trend"):
        p["groups"] = groups or [{"label": name, "members": list(prev["regions"])}]
    elif groups and len(groups) > 1:
        p["type"], p["groups"] = "compare", groups
    else:
        p["aggregate"] = "sum"


def region_list_question(question: str) -> bool:
    """지표와 지역 단위 목록('구별' · '시도별' · '25개 구 중')을 함께 말한 질문은 연도가 없어도
    새 질문이다. 질문이 답의 모양(목록)을 스스로 정해 앞 질문의 모양을 이어받을 것이 없다.
    조건 바꾸기 길로 가면 보정(목록 범위 sido · 지역 단위)을 거치지 않고, _retype 이 지역 하나를
    보고 목록을 한 지역 값으로 바꾼다 (12/03 '전국 시군구별 인구 분포' 뒤 '서울시 구별 인구 분포'
    → 서울 합계 한 값)"""
    if says_context(question):
        return False
    return bool(qa.patterns.BY_REGION.search(question) and indicators.find_in_text(question))


def _dict_swap(changes: dict, conditions: dict) -> bool:
    """변경 추출이 지표를 사전 지표로 바꿨나: 사전 게이트로 사용자의 말을 다시 볼 대상"""
    name = str(changes.get("indicator") or "").strip()
    return bool(name) and indicators.spec(conditions.get("indicator") or "") is not None


# 변경 추출이 읽은 차트 모양: _turn 이 답에 남기고 handle 이 꺼내 마지막에 붙인다
CHART_READ = "_chart_read"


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
    lead = " ".join(x for x in (ask_conditions.period_text(conditions), where) if x)
    return f"{lead} {question.strip()}" if lead else None
