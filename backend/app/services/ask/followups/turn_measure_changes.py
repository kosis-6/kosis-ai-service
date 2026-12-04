"""후속 질문이 바꾸는 지표, 성별, 연령과 기간을 읽는다."""

from __future__ import annotations

import re
from typing import Any

from app.services import qa
from app.services.ask import ask_session, chart_views, periods, rephrase
from app.services.ask import conditions as ask_conditions
from app.services.ask.followups import (
    turn_inheritance,
    turn_measure_requests,
    turn_region_changes,
    turn_subject,
)
from app.services.ask.turns import turn_summary
from app.services.ask.turns.turn_request_kinds import FOLLOW_LEAD
from app.services.calculation import computing
from app.services.language import agegroup
from app.services.qa.patterns import SEX_SPLIT, SEX_TOTAL
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

BIRTH_RATIO_REVERSE_REPLY = re.compile(r"\s*(?:그럼\s*|그러면\s*)?반대(?:로)?(?:는|도)?\s*[?.!]*")


BIRTH_RATIO_COUNT_REPLY = re.compile(
    rf"\s*(?:그럼\s*|그러면\s*)?(?P<count>{qa.BIRTH_RATIO_COUNT})\s*명"
    r"\s*(?:당|으로|[을를]?\s*기준(?:으로)?)(?:은|는|도)?\s*[?.!]*"
)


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


def sex_split_question(question: str, state: dict) -> str | None:
    """남녀로 나눌 자료가 사전 표에 없는 지표면 앞 조건을 붙인 온전한 질문
    ('2025년 시도별 남녀 사망자 수 순위'). 성별 구분이 있는 다른 표는 새 질문 경로가 찾는다"""
    c = state["conditions"]
    if sex_view_changes(question, state):
        return None
    if by_region := turn_region_changes.region_sex_changes(question, c):
        c, _ = ask_conditions.apply_changes(c, by_region)
    elif not chart_views.only_splits_by_sex(question, state):
        return None
    name = c.get("term") or c.get("indicator")
    if not name or c.get("indicators") or c.get("type") not in computing.SEX_SPLIT_KINDS:
        return None
    if indicators.canonical_name(c.get("indicator") or "") in computing.NO_SEX_SPLIT:
        return None
    asked = {**c, "term": f"남녀 {name}", "indicator": f"남녀 {name}", "sex": "계"}
    if c["type"] == "rank":
        return turn_measure_requests.rank_question(asked)
    return f"{turn_inheritance.inherited_question(asked)}{' 추이' if c['type'] == 'trend' else ''}"


def sex_view_changes(question: str, state: dict) -> dict | None:
    """직전 답을 남녀로 나눠 보자는 말의 조건 변경 ('남녀로 나눠줘' · '남녀 묶음 막대로' ·
    '인구 피라미드로'). 이미 그렇게 나눈 답이면 None: 그림만 바꾸면 된다"""
    q, conditions = question.strip(), state["conditions"]
    chart = (state.get("last") or {}).get("chart") or {}
    if qa.patterns.PYRAMID.search(q):
        if chart.get("type") == "pyramid" or chart_views.chart_request(q) != "pyramid":
            return None
        if indicators.canonical_name(conditions.get("indicator") or "") != "총인구":
            return None
        changes: dict[str, Any] = {"type": "composition", "by": qa.patterns.AGE_SEX}
        if not conditions.get("regions"):
            changes["regions"] = {"op": "set", "value": [conditions.get("sido") or "전국"]}
        return changes
    if by_region := turn_region_changes.region_sex_changes(q, conditions):
        listed, _ = ask_conditions.apply_changes(conditions, by_region)
        splits = computing._splits_by_sex({**listed, "sex": "계"})
        return {**by_region, "split_sex": True} if splits else None
    if not chart_views.only_splits_by_sex(q, state):
        return None
    if conditions.get("type") == "composition" and conditions.get("by") in (None, "age"):
        # 연령대로 나눈 인구를 남녀로도 나눈다
        people = indicators.canonical_name(conditions.get("indicator") or "") == "총인구"
        return {"type": "composition", "by": qa.patterns.AGE_SEX} if people else None
    # 남자만 본 뒤의 '남녀로 나눠줘'도 나눈다
    splits = dynamic_indicator.survey_by_sex(
        conditions.get("dynamic_spec")
    ) or computing._splits_by_sex({**conditions, "sex": "계"})
    return {"split_sex": True} if splits else None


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
    if said := turn_region_changes.IN_SIDO_REPLY.fullmatch(question):
        regions = indicators.find_regions(said["place"])
    elif (conditions.get("sido") or conditions.get("within")) and (
        found := turn_region_changes.only_regions(question)
    ):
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
    q = (
        chart_views.condition_part(question)
        if chart_views.chart_shape(question)
        else question.strip()
    )
    if len(q) > ask_session.REPLY_MAX_CHARS or not (bands := qa.resolved_ages(q)):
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
    if conditions.get("type") != "rank" or not (
        said := turn_region_changes.ORDER_REPLY.fullmatch(question)
    ):
        return None
    return {"ascending": bool(said["low"] or said["asc"])}


def period_length_reply(question: str) -> bool:
    """'10년으로 늘려줘' · '기간을 3년으로'처럼 기간 길이만 말한 후속 질문"""
    return bool(
        turn_region_changes.PERIOD_LENGTH_REPLY.fullmatch(question)
        and periods.recent_years(question)
    )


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
        and bool(periods.recent_years(question))
    )


AMONG = re.compile(r"^\s*(?:그\s*중에?서?|이\s*중에?서?|그\s*가운데|그\s*안에서|거기서|여기서)\s*")


GROUP_NOUN_BEFORE_RATIO = (
    r"(?:인구|사람들?|주민들?)\s*(?:[의은는이가]\s*)?"
    r"(?=비율|비중|(?:몇\s*)?(?:%|퍼센트|프로))"
)


GENERIC_GROUP_RATIO = re.compile(rf"^(?:남성|여성|남자|여자)?\s*{GROUP_NOUN_BEFORE_RATIO}")


# 질문이 분모를 스스로 말하는 것 ("전체 가구 중", "서울 인구 중"): 직전 대상 안의 비율이 아니다
OWN_BASE = re.compile(r"[가-힣]\s*(?:중에?서?|가운데)\s")


# 나눈 분류와 세는 것을 함께 말한 비율 ('가구원수별 가구 비율'): 앞 대상의 비율이 아니다
OWN_SHARE = re.compile(r"[가-힣]별\s*[가-힣]{2,}\s*(?:비율|비중|구성비)")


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
                term = ask_conditions._without_gender(term, other)
            term = f"{gender} {term}"
    return term


def ratio_followup(question: str, state: dict) -> str | None:
    c = state.get("conditions") or {}
    q = question.strip()
    if len(q) > ask_session.REPLY_MAX_CHARS + 10 or not dynamic_indicator.PCT_ASK.search(q):
        return None
    if c.get("type") not in ("value", "compare", "trend"):
        return None
    rest = AMONG.sub("", q).strip()
    if rephrase.bare_rate(q):
        return None  # 분자 없이 비율만 요청하면 변경 해석에서 직전 조건을 본다.
    if OWN_BASE.search(rest) or OWN_SHARE.search(rest):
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
    if turn_subject.names_indicator(indicator_text, {}):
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
    return " ".join(p for p in (ask_conditions.period_text(c), where, f"{term} 중 {rest}") if p)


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
    if kind is None and turn_summary.VIEW_ASK.search(question):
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
