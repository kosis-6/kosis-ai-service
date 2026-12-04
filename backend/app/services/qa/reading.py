"""질문 문장만으로 계산 방식(순위·추이·비교 등)을 읽는 단계."""

import re

from app.services.ask import ask_followup
from app.services.language import agegroup, timeref
from app.services.qa import grounding, measures, parsing, patterns, which_year
from app.services.qa.patterns import (
    BOTH_ENDS,
    BY_REGION,
    CAUSAL,
    CHANGE_ASK,
    CHANGE_RANK,
    CHANGED,
    DIRECTION_WORDS,
    FOCUS_WORDS,
    FUTURE_WORDS,
    JUDGE_CHANGE,
    LATEST,
    LATEST_KINDS,
    LEVEL_CITY,
    NATIVE_TOP_N,
    PER_YEAR,
    PREDICT,
    PREDICT_GUESS,
    PREV_YEAR,
    RANK_ASK,
    RATIO_ASK,
    REBOUND,
    RECENT,
    SINCE,
    SPAN,
    STREAK,
    SUM_WORDS,
    THESE_DAYS,
    TOP_N,
    UNTIL,
    WHICH_LARGER,
    YEAR,
    YEAR_EXTREME,
)
from app.services.statistics import indicators


def _said_years(question, parsed):
    """질문의 말이 가리키는 연도: 숫자 연도와 낱말 시점('내년' · '3년 뒤')을 푼 해"""
    years = [int(y) for y in YEAR.findall(question)]
    for ref in parsed.get("time_refs") or []:
        years += [ref[k] for k in ("year", "start", "end") if isinstance(ref.get(k), int)]
    return years


def _says_period(question, parsed):
    """어느 기간에서 찾을지 질문이 말했는가 ('전년보다'는 견줄 기준이라 기간이 아니다)"""
    text = PREV_YEAR.sub(" ", question)
    return bool(
        parsed.get("time_refs")
        or any(p.search(text) for p in (SPAN, SINCE, UNTIL, RECENT, THESE_DAYS))
        or patterns._says_year(text)
    )


# 해마다의 값을 묻는 말
YEARLY_WORDS = re.compile(r"추이|흐름|추세|변화|변했|변해|바뀌|바뀐|연도별|년도별|해마다|매년")


def _as_one_region(question, group):
    """묶음의 추이를 한 덩어리로 보는가. 도시 목록 · '각각' · '시도별'은 한 곳씩"""
    return not (
        grounding._city_list(group)
        or grounding.EACH_MEMBER.search(question)
        or BY_REGION.search(question)
    )


def _read_question(question, parsed, fix):
    kind = parsed.get("type")
    if kind in ("value", "compare", "trend") and (groups := grounding.side_by_side(question)):
        regions = list(dict.fromkeys(m for g in groups for m in g["members"]))
        word = " · ".join(g["label"] for g in groups)
        fix("regions", regions, f"'{word}'")
        parsed["group"] = word
        if kind != "value" or not SUM_WORDS.search(question):
            parsed["groups"] = groups
            if kind == "value":
                fix("type", "compare", "묶음끼리 함께 물음")
                kind = "compare"
    elif group := grounding.region_group(question):
        word, regions = grounding._with_named_regions(question, *group)
        fix("regions", regions, f"'{word}'")
        parsed["group"] = word
        kind = grounding._group_against_others(
            parsed, group[1], regions, group[0], kind, fix, question
        )
        if kind == "trend" and not parsed.get("groups") and _as_one_region(question, group[0]):
            parsed["groups"] = [{"label": word, "members": regions}]
    if SUM_WORDS.search(question) or (parsed.get("group") and kind == "value"):
        parsed["aggregate"] = "sum"
    if parsed.get("groups") and kind == "trend" and YEARLY_WORDS.search(question):
        parsed.pop(
            "aggregate", None
        )  # '수도권 인구 합계 추이': 해마다의 합계이지 해를 더하지 않는다
    if parsed.get("group") and kind == "compare":
        parsed.pop("aggregate", None)

    if CAUSAL.search(question) and kind not in ("causal", "composition", "other"):
        fix("type", "causal", "원인·효과를 묻는 질문")
        kind = "causal"
    if kind not in ("other", "parse_error") and (cond := measures.unsplit_condition(question)):
        parsed["unsupported_condition"] = cond
    guess = patterns.asks_guess(question)
    if guess:
        parsed["guess"] = True
    predicts = PREDICT.search(question) or PREDICT_GUESS.search(question)
    if predicts and kind not in ("other", "parse_error"):
        lo, hi = indicators._data_years()
        # 미래 연도는 질문 이해의 연도가 아니라 질문의 말에서 센다: 이 단계는 '내년' 같은 낱말
        # 시점을 연도로 고치기 전이라, 질문 이해가 적은 연도에 기대면 판단이 흔들린다
        if JUDGE_CHANGE.search(question) or not any(y > hi for y in _said_years(question, parsed)):
            parsed["prediction"] = True
    if (
        guess
        and kind not in ("other", "parse_error")
        and FUTURE_WORDS.search(question)
        and DIRECTION_WORDS.search(question)
    ):
        parsed["prediction"] = True
    if (m := SPAN.search(question)) and kind in ("value", "trend", "causal"):
        start, end = sorted((int(m[1]), int(m[3])))
        if kind == "value":
            fix("type", "trend", "두 연도 사이 변화")
        if (parsed.get("start_year"), parsed.get("end_year")) != (start, end):
            fix("start_year", start, "질문의 기간")
            fix("end_year", end, "질문의 기간")

    asked = {}
    fixed_end = any(r["kind"] == "span_until" for r in parsed.get("time_refs") or [])
    for mode, pattern in YEAR_EXTREME.items():
        if pattern.search(question):
            asked["extreme"] = mode
    if parsing.asks_meaning(question):
        asked["meaning"] = True
    if STREAK.search(question):
        asked["streak"] = "negative" if re.search(r"유출|빠져|감소|줄", question) else "positive"
        if not fixed_end and not SPAN.search(question) and not SINCE.search(question):
            for key in ("start_year", "end_year"):
                if parsed.get(key):
                    fix(key, None, "연속 기간은 수록 기간 전체에서 셈")
    if REBOUND.search(question):
        asked["rebound"] = True
    if PER_YEAR.search(question):
        asked["per_year"] = True
    if (parsed.get("indicator") or parsed.get("term")) and (want := which_year.read(question)):
        asked["year_of"] = want
        asked.pop("extreme", None)
    by_year = {"extreme", "streak", "rebound", "per_year", "year_of"} & set(asked)
    if {"extreme", "year_of"} & by_year and not _says_period(question, parsed):
        asked["from_start"] = True
        for key in ("start_year", "end_year", "year"):
            if parsed.get(key):
                fix(key, None, "어느 해인지는 수록 기간 전체에서 찾음")
    if (
        kind == "value"
        and not by_year
        and CHANGED.search(question)
        and not RANK_ASK.search(question)
        and not CHANGE_RANK.search(question)
        and len(parsed.get("regions") or []) <= 1
    ):
        # '작년에 몇 명이나 늘었어?' · '요새 많아졌어?': 한 시점의 값이 아니라 그동안 바뀐 정도다.
        # 기간은 아래 시점 보정이 정한다 (낱말 시점 하나면 그해의 전년 대비, 없으면 최근 추이)
        fix("type", "trend", "바뀐 정도를 물음")
        kind = "trend"
    if not fixed_end and (m := RECENT.search(question)):
        asked["recent"] = int(m[2])
    elif (
        not fixed_end
        and LATEST.search(question)
        and not YEAR.search(question)
        and not timeref.resolve(question)
    ):
        asked["latest"] = True
        if THESE_DAYS.search(question):
            asked["these_days"] = True
        if kind == "trend" and not by_year and not CHANGE_ASK.search(question):
            fix("type", "value", "최근 값을 물음 (변화를 묻지 않음)")
            for key in ("start_year", "end_year"):
                if parsed.get(key):
                    fix(key, None, "최근 값을 물음")
            kind = "value"
        if kind in LATEST_KINDS and parsed.get("year"):
            fix("year", None, "최근 값은 자료 마지막 해")
        elif kind == "trend":
            for key in ("start_year", "end_year", "year"):
                if parsed.get(key):
                    fix(key, None, "최근 추이는 자료 마지막 해까지")
    elif (
        kind in LATEST_KINDS
        and not by_year
        and not YEAR.search(question)
        and not patterns._says_year(question)
        and not timeref.resolve(question)
        and not SPAN.search(question)
        and not SINCE.search(question)
        and indicators.spec(parsed.get("indicator")) is not None
    ):
        asked["latest"] = True
    elif (
        kind == "trend"
        and not by_year
        and not patterns._says_year(question)
        and not SPAN.search(question)
        and not SINCE.search(question)
        and not ask_followup.FROM_PAST.search(question)
    ):
        for key in ("start_year", "end_year", "year"):
            if parsed.get(key):
                fix(key, None, "기간을 말하지 않음 → 자료 마지막 해까지 최근 6개 연도")
    if ask_followup.FROM_PAST.search(question) and not SPAN.search(question):
        asked["from_start"] = True
        if parsed.get("start_year"):
            fix("start_year", None, "'과거부터'는 수록 첫해부터")
        until = int(m[1]) if (m := UNTIL.search(question)) else None
        if parsed.get("end_year") != until:
            fix("end_year", until, "질문의 끝 연도" if until else "'과거부터'는 최신까지")
        if kind != "trend":
            fix("type", "trend", "과거부터의 변화를 물음")
            kind = "trend"
    if (
        kind == "trend"
        and (m := UNTIL.search(question))
        and not SPAN.search(question)
        and parsed.get("end_year") != int(m[1])
    ):
        # '2025년까지 서울 인구' 추이: 끝 연도를 비우면 자료 마지막 달(최신 월)까지 간다
        fix("end_year", int(m[1]), "질문의 끝 연도 ('까지')")
        fix("year", int(m[1]), "질문의 끝 연도")
    fixed_span = any(r.get("kind") == "span_from" for r in parsed.get("time_refs") or [])
    if (m := SINCE.search(question)) and not SPAN.search(question) and not fixed_span:
        asked["since"] = int(m[1])
        if parsed.get("start_year") != int(m[1]):
            fix("start_year", int(m[1]), "질문의 시작 연도")
        if parsed.get("end_year"):
            fix("end_year", None, "'이후'는 최신 연도까지")
    if (by_year or (asked.get("recent") and parsed.get("aggregate"))) and kind != "trend":
        fix("type", "trend", "연도별 변화를 물음")
    if (
        PREV_YEAR.search(question)
        and not {"extreme", "year_of"} & by_year
        and parsed.get("type") in ("value", "trend", "compare")
    ):
        text = PREV_YEAR.sub(" ", question)
        said = YEAR.search(text) or patterns._says_year(text) or timeref.resolve(text)
        year = parsed.get("year") or parsed.get("end_year")
        if parsed.get("type") != "trend" and (year or not said):
            fix("type", "trend", "전년 대비를 물음")
        if not said:
            # 어느 해인지 말하지 않았으면 이 자료의 마지막 해와 그 앞 해를 견준다
            asked["recent"] = 2
            for key in ("year", "start_year", "end_year"):
                if parsed.get(key):
                    fix(key, None, "전년 대비는 자료 마지막 해와 그 앞 해")
        elif year:
            fix("start_year", year - 1, "전년 대비")
            fix("end_year", year, "전년 대비")
    if RATIO_ASK.search(question):
        asked["ratio"] = True
    if WHICH_LARGER.search(question):
        asked["which_larger"] = True
    if parsing.stage_asked(question):
        asked["stage"] = True
    parsing._add_survey_conditions(question, parsed, asked)
    focus = [label for word, label in FOCUS_WORDS.items() if word in question]
    if focus:
        asked["focus"] = list(dict.fromkeys(focus))
    if asked:
        parsed["asked"] = asked

    # 변화를 묻지 않는데 추이로 읽은 것도 순위다 ('작년에 … 제일 많이 남는 시도 3곳')
    readable = ("value", "compare") + (() if CHANGE_ASK.search(question) else ("trend",))
    if (
        parsed.get("type") in readable
        and RANK_ASK.search(question)
        and not by_year
        and len(parsed.get("regions") or []) <= 1
    ):
        fix("type", "rank", "가장 높은·낮은 지역을 물음")
        level = None
        if "시도" in question:
            level = "시도"
        elif re.search(r"시군구|구\b", question):
            level = "시군구"
        if level and parsed.get("level") != level:
            fix("level", level, "질문의 지역 수준")
        if parsed.get("regions") and level == "시군구":
            fix("sido", parsed["regions"][0], "순위 범위")
        fix("regions", [], "순위")
    if parsed.get("type") == "rank":
        if LEVEL_CITY.search(question) and parsed.get("level") != "시":
            fix("level", "시", "전국 시 중 순위")
        rank_regions = parsed.get("regions") or []
        if (
            parsed.get("level") in ("시군구", "시")
            and not parsed.get("sido")
            and len(rank_regions) == 1
            and not re.search(r"몇\s*(?:위|등)|등수", question)
            and indicators.resolve_region(rank_regions[0]).get("kind") == "시도"
        ):
            # 시군구 순위인데 시도 하나가 범위(sido)가 아닌 지역(regions)에만 들어온 모양
            # ('경기도 내 시군구 인구 순위'): 그 시도를 범위로 (전국 229곳이 되지 않게)
            fix("sido", rank_regions[0], "시도 안의 순위 범위")
            fix("regions", [], "시도 안의 지역 순위")
        order = patterns.said_order(question)
        if order is True and not parsed.get("ascending"):
            fix("ascending", True, "가장 낮은 순위")
        elif order is False and parsed.get("ascending"):
            fix("ascending", False, "높은 순위")
        if parsed.get("indicator") == "순이동" and re.search(r"빠져나간|유출", question):
            if not parsed.get("ascending"):
                fix("ascending", True, "순유출이 큰 순 = 순이동이 낮은 순")
        if re.search(r"몇\s*위", question):
            regions = parsed.get("regions") or [
                r for r in indicators.find_regions(question) if r != "전국"
            ]
            if regions:
                parsed["target"] = regions[0]
                parsed["top"] = None
    if parsed.get("type") == "rank" and BOTH_ENDS.search(question) and parsed.get("top"):
        fix("top", None, "가장 높은 곳과 낮은 곳을 함께 물음")
        if parsed.get("ascending"):
            fix("ascending", False, "높은 순으로 보여줌")
    if parsed.get("type") in ("rank", "composition", "trend"):
        if m := TOP_N.search(question):
            n = int(m[2] or m[3])
        elif m := NATIVE_TOP_N.search(question):
            n = agegroup.NATIVE_UNITS[m[1]]
        else:
            n = None
        if n is not None and parsed.get("top") != n and n < 50:
            fix("top", n, "질문의 개수")

    if parsed.get("type") == "compare" and "전국" in question:
        regions = parsed.get("regions") or []
        if "전국" not in regions:
            fix("regions", [*regions, "전국"], "전국 평균과 비교")
