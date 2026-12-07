from __future__ import annotations

import copy

from app.services import qa
from app.services.ask import ask_followup
from app.services.ask import conditions as ask_conditions
from app.services.ask.followups import turn_measure_changes, turn_subject
from app.services.ask.turns import turn_summary
from app.services.language.josa import josa
from app.services.observability import flow
from app.services.qa.patterns import LATEST as LATEST_WORD
from app.services.statistics import indicators


def inherit(
    parsed: dict,
    sources: dict,
    prev: dict,
    prev_sources: dict,
    question: str = "",
    said_alone: str = "",
    subject: str = "",
) -> tuple[dict, dict]:
    """이어 묻는 말에 직전 질문의 조건을 채운다.

    Args:
        parsed: 이번 질문에서 읽은 조건.
        sources: 이번 조건마다의 출처.
        prev: 직전 질문의 조건.
        prev_sources: 직전 조건마다의 출처.
        question: 직전 지역과 기간을 붙인 질문.
        said_alone: 붙이기 전 사용자가 한 말. 낱말 하나만 말했는지 볼 때 쓴다.
        subject: 나눠 묻는 말의 지표. 사전에 없는 이름이어도 앞 지표를 이어받지 않는다.

    Returns:
        채운 조건과 조건마다의 출처.
    """
    p, s = copy.deepcopy(parsed), dict(sources)
    kind = p.get("type")
    if kind in ask_conditions.NO_CONDITIONS or prev.get("type") in ask_conditions.NO_CONDITIONS:
        return p, s
    alone = said_alone or question
    word = turn_subject.said_other_subject(alone, p.get("regions")) if alone else None
    if word and not turn_subject.names_indicator(question, p):
        if not p.get("indicator") and not p.get("term"):
            p["term"] = word
        flow.add("지표 이어받기", "안 함", "질문이 " + josa(f"'{word}'", "을를") + " 물음")
    elif (
        question
        and prev.get("indicator")
        and not subject
        and not turn_subject.names_indicator(question, p)
    ):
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
    said_latest = bool(question and LATEST_WORD.search(question))
    if (
        question
        and kind == "value"
        and prev.get("type") in ("trend", "compare", "rank")
        and s.get("regions") == "default"
        and s.get("period") == "default"
        and not said_latest
        and not turn_summary.VIEW_ASK.search(question)
        and turn_subject.names_indicator(question, parsed)
    ):
        for key in turn_summary.KEEP_VIEW:
            p[key] = copy.deepcopy(prev.get(key))
        if prev.get("open_end"):
            p["year"] = p["end_year"] = None
        kind = p.get("type")
        if prev_sources.get("period") in ("user", "inherited"):
            s["period"] = "inherited"
    if (
        prev.get("pairs")
        and kind in qa.PAIR_KINDS
        and s.get("regions") == "default"
        and s.get("period") == "default"
    ):
        p["pairs"] = copy.deepcopy(prev["pairs"])
        p["regions"] = [pair[0] for pair in prev["pairs"]]
        p["year"], p["start_year"], p["end_year"] = prev.get("year"), None, None
        p["type"] = kind = "value"
        s["regions"] = s["period"] = "inherited"
    if s.get("regions") == "default" and kind != "rank" and prev.get("regions"):
        p["regions"] = list(prev["regions"])
        s["regions"] = "inherited"
        turn_subject._inherit_group(p, prev, kind)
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
            and turn_subject.region_list_question(question)
        ):
            p["year"], p["start_year"], p["end_year"] = prev["year"], None, None
            if (p.get("asked") or {}).get("latest"):
                p["asked"] = {**p["asked"], "latest": False}
            s["period"] = "inherited"
        elif kind == prev.get("type"):
            for key in ("year", "start_year", "end_year"):
                p[key] = prev.get(key)
            if prev.get("open_end"):
                p["year"] = p["end_year"] = None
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
    """변경 추출이 낸 지역 단위를 표준 값으로 바꾸고 범위를 맞춘다.

    시도 한 곳과 시군구 단위를 함께 말했으면('서울 구별로') 그 시도 안의 시군구 순위로, 시 한 곳이면
    그 시 안의 구 목록으로 바꾼다. 지역을 빠뜨렸으면 질문이 말한 지역을 쓴다.

    지역을 더하거나 뺀 변경, 범위를 이미 적은 변경, 순위가 아닌 유형은 단위만 고친다. 범위(sido,
    within)는 순위만 읽어 다른 유형에서 옮기면 전국으로 답하게 된다.
    """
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
        names = ask_conditions._names(region.get("value"))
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


def inherited_question(parsed: dict) -> str:
    where = ", ".join(parsed.get("regions") or [])
    what = parsed.get("term") or parsed.get("indicator") or ""
    for name in parsed.get("indicators") or [] if not what else []:
        what = f"{qa._josa(what, '과와')} {name}" if what else name
    if (
        parsed.get("indicator") in qa.BIRTH_RATIO_OPPOSITE
        and (base := parsed.get("birth_ratio_base")) is not None
    ):
        what = qa.birth_ratio_label(parsed["indicator"], base)
    return " ".join(
        p
        for p in (
            ask_conditions.period_text(parsed),
            where,
            turn_measure_changes._with_demographics(what, parsed),
        )
        if p
    )


def asks_new_numbers(question: str, answered: list[dict] | None = None) -> bool:
    """대화 보고서로 고른 말이 새 통계를 묻는지 본다.

    Args:
        question: 사용자 질문.
        answered: 이 대화에서 이미 낸 답 목록.

    Returns:
        지표나 연도를 말했는데 그 답이 대화에 없으면 True. 지역만 말한 것은 보고서 범위로 본다.
    """
    if not (indicators.find_in_text(question) or ask_followup.has_explicit_year(question)):
        return False
    return not talked_about(answered, turn_summary.talk_scope(question))


def talked_about(answered: list[dict] | None, scope: dict[str, set]) -> bool:
    """말한 범위의 답이 이 대화에 있나."""
    return any(turn_summary.in_scope(a.get("figure") or {}, scope) for a in answered or [])
