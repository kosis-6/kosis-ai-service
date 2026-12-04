"""질문이 원하는 조회 방식, 성별, 지역 범위를 보정한다."""

from app.services.language import agegroup, monthref
from app.services.qa import grounding, parsing, patterns, reading
from app.services.qa.corrections import indicator_correction, period_correction
from app.services.qa.patterns import (
    AGE_SEX,
    AGE_STEP,
    BIRTH_GENDER_WORDS,
    BIRTH_RATIO_OPPOSITE,
    BY_REGION,
    COMPOSITION_WORDS,
    GENDER_WORDS,
    HOUSEHOLD_MEMBER_GENDER,
    NATIONAL_NAMES,
    NATIONWIDE,
    NO_REGION_TYPES,
    SEX_IMPLIED,
    SEX_SPLIT,
    SEX_TOTAL,
)
from app.services.statistics import indicators, lookup


def correct_scope(question, parsed, kind, ages, birth_ratio, birth_ratio_base, today, fix):
    sp = indicators.spec(parsed.get("indicator"))
    is_comp = sp is not None and lookup.kind_of(sp) == "composition"
    group_compare = False
    not_composition = False
    age_axis = indicator_correction._age_axis(question, parsed, ages)
    if age_axis == "age":
        if kind != "composition":
            fix("type", "composition", "연령대별 인구")
            kind = "composition"
        if parsed.get("by") not in (None, "age"):
            fix("by", "age", "연령대별 인구")
        step = AGE_STEP.search(question)
        if step or not COMPOSITION_WORDS.search(question):
            # 구성비를 묻지 않으면 세 연령층의 비중이 아니라 연령대마다의 사람 수로 답한다
            parsed["age_step"] = int(step[1]) if step else 5
            period_correction._last_of_years(question, parsed, fix)
        if not parsed.get("regions"):
            fix("regions", ["전국"], "지역을 말하지 않음")
    elif age_axis == AGE_SEX:
        if kind != "composition":
            fix("type", "composition", "연령대별 남녀 인구")
            kind = "composition"
        fix("by", AGE_SEX, "연령대별 남녀 인구")
        if step := AGE_STEP.search(question):
            parsed["age_step"] = int(step[1])
        if not parsed.get("regions"):
            fix("regions", ["전국"], "지역을 말하지 않음")
        period_correction._last_of_years(question, parsed, fix)
    elif is_comp and kind not in ("composition", "causal"):
        fix("type", "composition", "구성비 지표")
    elif kind == "composition" and not is_comp:
        population = sp is None or sp["name"] == "총인구"
        if not population and patterns.SHARE_BY.search(question):
            indicator_correction._hard_ungrounded(parsed, "지표를 한 분류로 나눈 구성비")
        elif not (population and COMPOSITION_WORDS.search(question) and not ages):
            kind = "rank" if BY_REGION.search(question) else "value"
            fix("type", kind, "구성·비중을 묻지 않음")
            not_composition = True
    # 묶음 규칙은 유형을 고친 뒤에 본다: 질문 이해가 구성비로 읽은 '영남권 시도별 인구'도 묶음이다
    if (
        kind in ("value", "rank", "compare")
        and not is_comp
        and grounding._by_group_members(question)
    ):
        # '영남권 시도별 … 비교' · '수도권 지역별' · '광역시별': 묶음 지역끼리 비교.
        # 지역별 목록(_read_region_list)으로 가면 전국 순위가 되거나('시별' → 첫 시도의 구 순위)
        # 묶음이 사라진다
        group_compare = True
        if kind != "compare":
            fix("type", "compare", "묶음 안 지역별 비교")
            kind = "compare"
    elif not_composition and kind == "rank":
        grounding._region_list(question, parsed, fix)
    parsing._apply_time(question, parsed, fix, today)
    by_region_change = (
        not is_comp and not group_compare and grounding._read_region_list(question, parsed, fix)
    )
    reading._read_question(question, parsed, fix)
    # 질문 문장으로 읽은 유형(순위 · 추이 · 원인)을 아래 시점 보정이 그대로 본다
    kind = parsed.get("type")

    gender_question = HOUSEHOLD_MEMBER_GENDER.sub("가구", question)
    if sp and sp["name"] in BIRTH_RATIO_OPPOSITE:
        if birth_ratio_base is not None and sp["name"] == birth_ratio:
            parsed["birth_ratio_base"] = birth_ratio_base
        if parsed.get("sex") != "계":
            fix("sex", "계", "출생성비의 성별은 분자와 분모에 적용")
        parsed.pop("split_sex", None)
    else:
        words = BIRTH_GENDER_WORDS if agegroup.BIRTH.search(question) else GENDER_WORDS
        genders = [sex for sex, pattern in words.items() if pattern.search(gender_question)]
        if len(genders) == 1 and (
            parsed.get("sex") in (None, "", "계") or gender_question != question
        ):
            fix("sex", genders[0], "질문의 성별 표현")
        both = len(genders) == 2 or (not genders and SEX_SPLIT.search(gender_question))
        if parsed.get("sex") in ("남", "여"):
            if both:
                fix("sex", "계", "남녀를 함께 물음")
            elif not genders and not SEX_IMPLIED.search(gender_question):
                fix("sex", "계", "성별을 말하지 않음")
        if both and kind != "composition" and not SEX_TOTAL.search(gender_question):
            parsed["split_sex"] = True
            if kind == "compare" and len(parsed.get("regions") or []) == 1:
                fix("type", "value", "한 지역의 남녀 비교")
    mref = monthref.find(question)
    if mref and "y0" not in mref and parsed.get("type") in (None, "value", "other"):
        fix("months", [mref["m0"], mref["m1"]], f"'{mref['expr']}' = 달 묶음 합")
    if (
        kind == "composition"
        and parsed.get("by") not in ("sex", AGE_SEX)
        and SEX_SPLIT.search(gender_question)
    ):
        fix("by", "sex", "질문의 남녀 구성 표현")

    grounding._full_region_names(question, parsed, fix)
    grounding._rank_in_province(question, parsed, fix)
    grounding._ground_regions(question, parsed, fix)

    if NATIONWIDE.search(question) and kind not in NO_REGION_TYPES:
        regions = parsed.get("regions") or []
        if not regions or all(r in NATIONAL_NAMES for r in regions):
            fix("regions", ["전국"], "질문의 전국 표현")
    return kind, mref, by_region_change
