"""질문 본문의 시점과 비교 기간을 조회 조건으로 변환한다."""

import re

from app.services.language import timeref
from app.services.qa.patterns import (
    NOW_WORD,
    PERIOD_KINDS,
    YEAR,
    YEAR_NUMBER,
    YEAR_VS_NOW,
)
from app.services.retrieval import slots
from app.services.statistics import indicators


def _word_years(parsed):
    """_apply_time 이 푼 낱말 시점(작년 · 재작년 …)의 연도들 (중복 없이)"""
    return {
        r["year"]
        for r in parsed.get("time_refs") or []
        if r.get("kind") == "word" and r.get("year")
    }


def _apply_time(question, parsed, fix, today):
    """상대 기간은 코드가 질문에서 직접 알아보고(timeref.find: 표현 · 종류 · N) 연도도
    규칙표(timeref.period)가 센다. LLM은 오늘이 언제인지 모르고 산수도 틀린다:
    "2020년이랑 작년"의 작년을 2024로, "10년 동안"의 끝을 2024로, '최근 5년'을 6개 해로 적었다.
    여기서 고치는 것은 지금까지 코드가 풀지 못한 모양뿐이다.
      기간(최근 N년 · N년 동안 · N년 전보다 · ○년부터 N년 동안 · 지금까지): 시작 · 끝
      숫자 연도 + 낱말 시점인 추이("2018년이랑 작년"): 두 해를 시작 · 끝으로
      낱말 시점 둘("작년이랑 재작년"): 두 해를 시작 · 끝으로 (추이 2점)
      N년 뒤: 그 해
    작년 · N년 전 한 시점은 아래 timeref.resolve 가 지금처럼 푼다.
    상대 기간을 풀었는데 질문에 숫자 연도가 없으면, HCX가 직접 채운 시작 · 끝은 버린다"""
    refs = timeref.find(question)
    if not refs:
        parsed.pop("time_refs", None)
        touched = _year_vs_now(question, parsed, fix, today)
        _drop_unsaid_years(question, parsed, fix, touched)
        return
    end = None
    said = sorted({int(y) for y in YEAR.findall(question)})
    kind_now, resolved, touched = parsed.get("type"), [], set()

    def put(key, value, why):
        touched.add(key)
        if parsed.get(key) != value:
            fix(key, value, why)

    for ref in refs:
        if end is None and ref["kind"] in ("recent", "span", "compare_ago"):
            end = indicators._data_years()[1]
        got = timeref.period(ref, today, end)
        resolved.append({"expr": ref["expr"], "kind": ref["kind"], "n": ref.get("n"), **got})
        why = f"'{ref['expr']}'"
        if ref["kind"] in PERIOD_KINDS:
            if ref["kind"] == "span_until" and kind_now == "value":
                fix("type", "trend", "끝 연도와 기간을 물음")
                kind_now = "trend"
            if "start" in got:
                put("start_year", got["start"], f"{why} = {got['start']}년부터")
            if "end" in got:
                shown = f"{got['end']}년까지" if got["end"] else "자료 마지막 해까지"
                put("end_year", got["end"], f"{why} = {shown}")
        elif "year" in got and len(said) == 1 and kind_now == "trend" and ref["kind"] != "later":
            lo, hi = sorted((said[0], got["year"]))
            put("start_year", lo, f"{why} = {got['year']}년 (올해 {today.year} 기준)")
            put("end_year", hi, f"{why} = {got['year']}년 (올해 {today.year} 기준)")
        elif ref["kind"] == "later" and not said and kind_now != "trend":
            put("year", got["year"], f"{why} = {got['year']}년 (올해 {today.year} 기준)")
    words = sorted({r["year"] for r in resolved if r.get("kind") == "word" and r.get("year")})
    if len(words) >= 2 and not said:
        # "작년이랑 재작년 비교": 낱말 시점이 둘이면 두 해를 시작 · 끝으로 (추이 2점)
        put("start_year", words[0], f"낱말 시점 {len(words)}개 = {words[0]}년부터")
        put("end_year", words[-1], f"낱말 시점 {len(words)}개 = {words[-1]}년까지")
        if kind_now == "value":
            fix("type", "trend", "두 시점을 견줌")
    if not said and not slots.short_years(question):  # "22년"처럼 두 자리로 말한 연도는 둔다
        keys = ["start_year", "end_year"]
        if kind_now == "trend" and any(r["kind"] in PERIOD_KINDS for r in refs):
            keys.append("year")
        for key in keys:
            if key not in touched and parsed.get(key):
                fix(key, None, "질문에 숫자로 없는 연도 (상대 기간은 코드가 센다)")
    _drop_unsaid_years(question, parsed, fix, touched)
    parsed["time_refs"] = resolved


def _year_vs_now(question, parsed, fix, today) -> set[str]:
    """'2000년과 최근 서울 인구 비교': 숫자 연도 하나와 지금을 견준다. '2000년부터 지금까지'
    (timeref until_now)와 같게 시작은 그 해, 끝은 비워 가장 최근 자료까지 본다. 그래야 올해 월별
    최신 달(2026년 10월 말)까지 들고, '2025년과 최근'처럼 연간 자료 마지막 해를 물어도 두 번째
    시점이 남는다. 끝이 없으면 '질문에 없는 연도'로 지워져 그 한 해 값으로 답했다 (11/30 S-21,
    #291 리뷰). 고친 칸 이름을 돌려준다"""
    said = sorted({int(y) for y in YEAR.findall(question)})
    if len(said) != 1 or not (m := YEAR_VS_NOW.search(question)):
        return set()
    if parsed.get("type") not in ("compare", "value", "trend", None) or said[0] >= today.year:
        return set()
    now = re.search(NOW_WORD, m[0])[0]
    why = f"'{said[0]}년과 {now}' = {said[0]}년부터 가장 최근 자료까지"
    if parsed.get("start_year") != said[0]:
        fix("start_year", said[0], why)
    for key in ("end_year", "year"):
        if parsed.get(key) is not None:
            fix(key, None, why)
    if parsed.get("type") != "trend":
        fix("type", "trend", "그 해와 최근 두 시점을 견줌 (그 사이 추이)")
    parsed["time_refs"] = [{"expr": now, "kind": "vs_now"}]
    return {"start_year", "end_year", "year"}


def _drop_unsaid_years(question, parsed, fix, touched):
    said = {int(y) for y in YEAR_NUMBER.findall(question)} | slots.short_years(question)
    if not said:
        return
    for key in ("year", "start_year", "end_year"):
        value = parsed.get(key)
        if key not in touched and isinstance(value, int) and value not in said:
            fix(key, None, "질문에 없는 연도")
