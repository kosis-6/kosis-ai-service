"""여러 지표, 비율, 순위와 지역 평균 조건을 보정한다."""

import re

from app.services.calculation import computing, cross_indicator, region_share
from app.services.qa import measures, patterns
from app.services.qa.corrections import indicator_correction, period_correction
from app.services.qa.patterns import (
    AXIS_REGION,
    BIRTH_CLEAR,
    BIRTH_HOW_MANY,
    BIRTH_PER_WOMAN,
    BIRTH_TOPIC,
    BY_REGION,
    CHANGE_RANK,
    DECREASE_WORDS,
    OTHER_AXIS,
    YEAR_ASKED,
)
from app.services.statistics import indicators, lookup


def _change_rank(question, parsed, fix):
    if parsed.get("cross") or not (m := CHANGE_RANK.search(question)):
        return
    if YEAR_ASKED.search(question):
        return
    many = parsed.get("top") or AXIS_REGION.search(question)
    if parsed.get("type") not in ("rank", "compare", "value", None) and not (
        parsed.get("type") == "trend" and many
    ):
        return
    parsed["rank_by"] = "decrease" if DECREASE_WORDS.search(m[0]) else "increase"
    if parsed.get("type") != "rank":
        fix("type", "rank", "변화량이 큰 지역을 물음")
    names = {name for *_, name in indicators.find_in_text(question)}
    if names == {"총인구"} and parsed.get("indicator") != "총인구":
        fix("indicator", "총인구", "'인구'의 변화량")
        parsed["grounded"] = True
        parsed.pop("ungrounded_by", None)


REGION_MEAN = re.compile(
    r"(시도|광역|시군구|구|군|지역|도시)\s*(별|들|마다)?\s*(의\s*)?평균(?!\s*(과|보다|이랑|대비))"
)


def _region_mean(question, parsed, fix):
    if parsed.get("cross") or parsed.get("rank_by") or not (m := REGION_MEAN.search(question)):
        return
    if parsed.get("type") not in ("value", "rank", "compare", None):
        return
    regions = [r for r in parsed.get("regions") or [] if r != "전국"]
    sido = parsed.get("sido")
    level = "시도" if m[1] in ("시도", "광역") or not (regions or sido) else "시군구"
    parsed["region_mean"] = True
    if parsed.get("type") != "rank":
        fix("type", "rank", "여러 지역 값의 평균")
    if parsed.get("level") != level:
        fix("level", level, "평균할 지역 수준")
    parsed["top"] = None
    if level == "시군구" and not sido and regions:
        fix("sido", regions[0], "평균할 범위")
    if level == "시도" and sido:
        fix("sido", None, "시도 평균")
    if parsed.get("regions"):
        fix("regions", [], "지역 평균")


def _mean_of_regions(q):
    r = computing._compute({**q, "region_mean": False, "top": None, "target": None})
    rows = [x for x in r.get("ranking") or [] if x.get("value") is not None]
    if r.get("status") != "ok" or not rows:
        return r
    mean = sum(x["value"] for x in rows) / len(rows)
    within = (q.get("regions") or [None])[0] or q.get("sido")
    if within:
        within = (indicators.resolve_region(within) or {}).get("display") or within
    scope = f"{within} " if within else ""
    unit_name = indicators.rank_level(q.get("level") or "시도")
    out = {k: v for k, v in r.items() if k not in ("ranking", "order", "level", "total_regions")}
    out.update(
        value=round(mean, 1 if r.get("kind") == "count" else 2),
        kind="value" if r.get("kind") == "count" else r.get("kind"),
        region=f"{scope}{len(rows)}개 {unit_name} 평균",
        formula=f"{len(rows)}개 {unit_name} 값의 합 ÷ {len(rows)} (단순 평균)",
    )
    return out


# 전체 인구의 성별 비율만 말한 이름 ('여성 비율' · '총인구 중 남자 비율')
SEX_SHARE = re.compile(
    r"(?:(?:총|전체)?\s*인구\s*(?:중|가운데)\s*)?(여성|여자|남성|남자)\s*(?:인구\s*)?(?:의\s*)?(?:비율|비중)"
)


# 전체 인구가 아닌 대상 안의 비율 ('1인 가구 중 여성 비율'): 앞에 인구 · 지역 말고 다른 말이 온다
SHARE_OF_OTHER = re.compile(r"(?<!인구)\s*(?:중|가운데)(?:에서?)?\s*(?:여성|여자|남성|남자)")


SEX_COUNT = re.compile(r"(?:총|전체)?\s*(여성|여자|남성|남자)\s*(?:총\s*)?인구(?:\s*수)?")


def _sex_share(question, parsed, fix):
    """'여성 비율이 가장 높은 시도': 전체 인구 중 한 성별의 비율은 주민등록인구로 바로 계산한다"""
    name = indicators.without_national(parsed.get("indicator") or "").strip()
    if one := SEX_COUNT.fullmatch(name):
        fix("indicator", "총인구", "한 성별의 인구")
        parsed.update(sex=one[1][0], term="총인구", grounded=True)
        for key in ("unsupported", "ungrounded_by"):
            parsed.pop(key, None)
        return
    said = SEX_SHARE.fullmatch(name)
    if said is None or SHARE_OF_OTHER.search(question) or parsed.get("cross"):
        return
    named = {name for *_, name in indicators.find_in_text(question)}
    if parsed.get("ages") or parsed.get("age_group") or named - {"총인구", *indicators.SEX_SHARES}:
        return
    if measures.population_modifier(question):
        return
    sex = "여자" if said[1][0] == "여" else "남자"
    if parsed["indicator"] != f"{sex} 인구 비율":
        fix("indicator", f"{sex} 인구 비율", "전체 인구 중 한 성별의 비율")
    if parsed.get("sex") != "계":
        fix("sex", "계", "성별은 지표에 들어 있음")
    if parsed.get("type") == "composition":
        fix("type", "rank" if BY_REGION.search(question) else "value", "한 성별의 비율")
        if parsed["type"] == "rank":
            fix("regions", [], "지역별 비율")
    parsed.update(term=f"{sex} 인구 비율", grounded=True, by=None)
    for key in ("unsupported", "ungrounded_by", "split_sex"):
        parsed.pop(key, None)


def _cross(question, parsed, fix):
    if parsed.get("indicator") == indicators.AGE_SHARE:
        return  # 총인구로 나누는 계산이 지표 안에 있다
    found = cross_indicator.detect(question) or cross_indicator.detect_partial(question)
    if found is None or parsed.get("type") == "causal":
        return
    if parsed.get("type") == "composition":
        # 'A 중 B가 차지하는 비중'처럼 다른 지표 안의 비중이면 두 지표를 나눈 값이다.
        # 한 지표를 항목으로 나눈 구성(연령대 · 남녀)은 두 지표가 아니라 여기 오지 않는다
        if found.form != "within" or found.num == found.den:
            return
        fix("type", "value", "다른 지표 안의 비중 (두 지표를 나눈 값)")
    if parsed.get("region_share"):
        return  # '강남3구 인구'를 다른 지표로 읽어 두 지표를 나누면 지역의 비중이 아니다
    if found.official:
        if parsed.get("indicator") != found.official:
            fix("indicator", found.official, f"{found.formula}의 공식 지표")
    else:
        fix("indicator", found.name, f"두 지표를 나눈 값 ({found.formula})")
        parsed["cross"] = found.as_dict()
    if found.operand_years:
        fix("type", "value", "명시한 두 연도의 값으로 하는 계산")
    elif parsed.get("type") in (None, "other", "parse_error"):
        fix("type", "trend" if parsed.get("start_year") else "value", "두 지표를 나눈 값")
    elif parsed.get("type") == "compare" and len(parsed.get("regions") or []) <= 1:
        fix("type", "value", "'대비'는 두 지표를 나눈 것 (비교할 지역이 하나)")
    parsed["term"] = found.official or found.name
    parsed["indicators"] = None
    asked = parsed.setdefault("asked", {})
    if (
        parsed.get("type") in patterns.LATEST_KINDS
        and not parsed.get("year")
        and "latest" not in asked
    ):
        # 연도를 말하지 않았으면 두 지표 모두 각자 마지막 해로 본다 (아래 계산이 같은 해로 맞춘다).
        # 질문 이해가 사전에 없는 비율 이름으로 읽어 앞 단계(_read_question)가 표시하지 못한 경우
        asked["latest"] = True
    parsed["grounded"] = True
    parsed.pop("ungrounded_by", None)
    parsed.pop("unsupported", None)
    if (found.plus or found.form == "sum") and not parsed.get("group"):
        parsed.pop("aggregate", None)


def correct_measures(question, parsed, fix):
    names = measures.asked_indicators(question)
    if (
        len(names) <= 1
        and parsed.get("type") in ("value", "trend", "compare")
        and (other := measures.unlisted_measure(question))
    ):
        parsed["also_asked"] = other
        indicator_correction._hard_ungrounded(parsed, "다른 지표도 함께 물음")
        rest = question.replace(other, " ")
        if (
            (parsed.get("ages") or parsed.get("age_group"))
            and measures._says_age(other)
            and not measures._says_age(rest)
        ):
            parsed["also_asked_ages"] = {k: parsed.get(k) for k in ("ages", "age_group")}
            if note := parsed.pop("age_note", None):
                parsed["also_asked_ages"]["age_note"] = note
            fix("ages", None, "연령은 함께 물은 지표의 조건")
            parsed["age_group"] = None
    # 목록(rank)도 지표마다 따로 계산해 합친다 ('경기도 시군별 출생아 수와 사망자 수 비교')
    if len(names) > 1 and parsed.get("type") in ("value", "trend", "compare", "rank"):
        parsed["indicators"] = names
    elif (
        BIRTH_PER_WOMAN.search(question)
        and re.search(r"낳", question)
        and parsed.get("indicator") in (None, "합계출산율", "출생아 수", "조출생률", *BIRTH_TOPIC)
    ):
        if parsed.get("indicator") != "합계출산율":
            fix("indicator", "합계출산율", "'한 명이 몇 명 낳는지'는 합계출산율")
        parsed["term"] = "합계출산율"
        parsed["grounded"] = True
        parsed.pop("ungrounded_by", None)
        parsed.setdefault("asked", {})["birth_explain"] = True
    elif BIRTH_HOW_MANY.search(question) and not BIRTH_CLEAR.search(question):
        if parsed.get("indicator") in (None, "합계출산율", "출생아 수", "조출생률", *BIRTH_TOPIC):
            fix("indicator", "합계출산율", "'얼마나 낳아'는 합계출산율 + 출생아 수")
            parsed["term"] = "합계출산율"
            parsed["grounded"] = True
            parsed.pop("ungrounded_by", None)
            parsed.pop("unsupported", None)
            if parsed.get("type") in (None, "other", "parse_error"):
                fix("type", "value", "'얼마나 낳아'")
            if parsed.get("type") in ("value", "trend", "compare"):
                parsed["indicators"] = ["합계출산율", "출생아 수"]
                parsed.setdefault("asked", {})["birth_pair"] = True

    _sex_share(question, parsed, fix)
    region_share.read(question, parsed, fix)
    if parsed.get("group") and parsed.get("type") == "value" and not parsed.get("region_share"):
        parsed["aggregate"] = "sum"  # 구성비로 읽었다가 값으로 고친 질문도 묶음 하나의 값
    _cross(question, parsed, fix)
    per_base = patterns.asks_per_base(question)
    if per_base and not parsed.get("cross") and not parsed.get("indicators"):
        # 기준 N명당 값을 물었는데 건수 지표로 읽었고 두 지표 나누기로도 잇지 못했다:
        # 사전 답(건수)은 물은 값이 아니다. 표 경로가 비율 표 · 비율 칸을 찾게 넘긴다
        chosen_spec = indicators.spec(parsed.get("indicator") or "")
        if chosen_spec is not None and lookup.kind_of(chosen_spec) == "count":
            indicator_correction._hard_ungrounded(parsed, "기준 N명당 값을 물었는데 건수 지표")
    _change_rank(question, parsed, fix)
    _region_mean(question, parsed, fix)
    other_axis = OTHER_AXIS.search(question) and not AXIS_REGION.search(question)
    if parsed.get("type") == "rank" and other_axis:
        parsed["rank_axis"] = OTHER_AXIS.search(question)[1]
        indicator_correction._hard_ungrounded(parsed, "순위 축이 지역이 아님")
    if housing := patterns.housing_population_condition(question):
        parsed["housing_condition"] = housing
    period_correction._one_region_years(question, parsed, fix)
    measures._scope_pairs(question, parsed, fix)
