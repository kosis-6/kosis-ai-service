"""질문의 연도와 월을 조회 기간으로 보정한다."""

import re

from app.services.calculation import computing
from app.services.language import timeref
from app.services.qa import parsing, patterns
from app.services.qa.corrections import indicator_correction
from app.services.qa.patterns import (
    CHANGE_ASK,
    SINCE,
    SPAN,
    YEAR,
)
from app.services.retrieval import slots
from app.services.statistics import indicators

SPAN_KINDS = ("recent", "span", "span_from", "span_until", "until_now", "vs_now")


RANGE_YEARS = re.compile(r"(?:19|20)\d{2}\s*년?\s*[~∼–-]\s*(?:19|20)\d{2}\s*년")


def _over_period(question: str, parsed: dict) -> bool:
    start, end = parsed.get("start_year"), parsed.get("end_year")
    refs = parsed.get("time_refs") or []
    if not start:
        return False
    if any(ref.get("kind") in SPAN_KINDS for ref in refs):
        return True
    if SINCE.search(question):
        return end is None or end > start
    return bool(end and end > start and RANGE_YEARS.search(question))


def _last_of_years(question, parsed, fix):
    """연령대별 인구는 한 해씩 보인다: 여러 해를 말했으면 마지막 해로 답하고 그 사실을 밝힌다"""
    years = sorted({int(y) for y in YEAR.findall(question)})
    if len(years) > 1:
        fix("year", years[-1], "연령대별 인구는 한 해씩")
        parsed["years_said"] = years


def _each_month_end(q, spans):
    """인구 계산 지표는 한 시점(그달 말)의 값이라 달을 더하지 않는다: 달 범위('1~3월')는
    달마다 그달 말 값이다. 추이는 그대로. 나눌 것이 없으면 None"""
    sp = indicators.spec(q.get("indicator") or "")
    if not (sp and sp.get("method") == "computed") or q.get("type") == "trend":
        return None
    if all(a == b for a, b in spans):
        return None
    return [[m, m] for m in dict.fromkeys(m for a, b in spans for m in range(a, b + 1))]


def _stock_months(parsed, fix):
    """한 해 안의 달 범위를 물은 인구 질문 ('2024년 1~3월 서울 인구') → 달마다 그달 말 값.
    해를 넘는 연월 범위는 그대로"""
    spans = [parsed["months"][:2]] if parsed.get("months") else []
    spans += list(parsed.get("months_each") or [])
    y0, y1 = parsed.get("start_year"), parsed.get("end_year")
    if (y0 and y1 and y0 != y1) or not (each := _each_month_end(parsed, spans)):
        return
    fix("months_each", each, "인구는 그달 말 값이라 달마다")
    parsed["months"] = None
    parsed.pop("dated_months", None)
    if y0 and y0 == y1:
        parsed["start_year"] = parsed["end_year"] = None
    if len(parsed.get("regions") or []) > 1 and parsed.get("type") == "value":
        fix("type", "compare", "여러 지역의 달 값")


def _one_region_years(question, parsed, fix):
    """두 연도 비교를 추이로 해석해 화면에도 기간을 표시한다. 지역이 여럿이면 지역별 추이로
    (끝 해 하나만 견주면 물은 시작 해가 말없이 빠진다)"""
    y0, y1 = parsed.get("start_year"), parsed.get("end_year")
    if not (
        parsed.get("type") == "compare"
        and len(parsed.get("regions") or []) >= 1
        and y0
        and y1
        and y0 != y1
        and not parsed.get("split_sex")
        and not parsed.get("indicators")
        and not parsed.get("group")
    ):
        return
    years = {int(year) for year in patterns.YEAR_NUMBER.findall(question)}
    years |= slots.short_years(question)
    years.update(ref["year"] for ref in parsed.get("time_refs") or [] if ref.get("year"))
    if {y0, y1} <= years:
        one = len(parsed["regions"]) == 1
        fix("type", "trend", f"{'한 지역' if one else '지역마다'}의 두 연도 비교는 그 기간의 추이")
        parsed["two_points"] = [y0, y1]


def correct_years(question, parsed, kind, today, by_region_change, fix):
    years = {int(y) for y in YEAR.findall(question)}
    spans = slots.decades(question, today)
    has_abs_year = bool(years or spans)
    single = len(years) == 1 and not SPAN.search(question) and not SINCE.search(question)
    if (
        single
        and not by_region_change
        and parsed.get("type") not in ("trend", "other", "parse_error")
    ):
        year = years.pop()
        if parsed.get("year") != year:
            fix("year", year, "질문의 연도")
    if (
        parsed.get("type") == "compare"
        and not by_region_change
        and not (parsed.get("start_year") and parsed.get("end_year"))
        and (m := SPAN.search(question))
        and int(m[1]) != int(m[3])
    ):
        # (12/01) 'A년과 B년 비교'인데 질문 이해가 연도 하나만 준 경우: 두 연도는 질문에 글자로
        # 있으니 코드가 읽는다. 같은 질문에 질문 이해가 한 번은 기간으로, 한 번은 연도 하나로 읽어
        # 답이 '한 해 값'으로 흔들렸다. 뒤의 _one_region_years 가 추이(두 시점 비교)로 바꾼다
        y0, y1 = sorted((int(m[1]), int(m[3])))
        fix("start_year", y0, "질문의 두 연도")
        fix("end_year", y1, "질문의 두 연도")
        if parsed.get("year") != y1:
            fix("year", y1, "질문의 두 연도 (끝 해)")

    if (
        not by_region_change
        and not has_abs_year
        and not timeref.SPAN_UNTIL.search(question)
        and (ref := timeref.resolve(question, today))
    ):
        if ref.open_end:
            if parsed.get("start_year") != ref.year:
                fix("start_year", ref.year, ref.describe(today))
            if parsed.get("end_year"):
                fix("end_year", None, "'부터'는 최신 연도까지")
            if kind == "value":
                fix("type", "trend", "기간의 변화를 물음")
                kind = "trend"
        elif kind not in ("trend", "other", "parse_error") and parsed.get("year") != ref.year:
            fix("year", ref.year, ref.describe(today))
        elif (
            kind == "trend"
            and not CHANGE_ASK.search(question)
            and not SPAN.search(question)
            and len(parsing._word_years(parsed)) < 2
        ):
            # 한 시점('작년에')만 말하고 변화를 묻지 않았는데 HCX가 추이로 읽은 경우
            # ("작년에 이사 들어온 사람이 나간 사람보다 많아?").
            # 낱말 시점이 둘("작년에 … 재작년이랑 비교하면")이면 _apply_time 의 시작 · 끝을 둔다
            fix("type", "value", "한 시점만 물음 (변화를 묻는 말 없음)")
            kind = "value"
            if parsed.get("year") != ref.year:
                fix("year", ref.year, ref.describe(today))
        elif (
            kind == "trend"
            and not SPAN.search(question)
            and parsing._word_years(parsed) == {ref.year}
        ):
            # 낱말 시점 하나에 변화를 물었다('작년에 얼마나 줄었어?' · '작년 한 해 감소 폭'):
            # 그해 한 해의 변화 = 전년 대비
            if parsed.get("year") != ref.year:
                fix("year", ref.year, ref.describe(today))
            if parsed.get("start_year") != ref.year - 1:
                fix("start_year", ref.year - 1, f"{ref.describe(today)}의 한 해 변화")
            if parsed.get("end_year") != ref.year:
                fix("end_year", ref.year, f"{ref.describe(today)}의 한 해 변화")
    if spans and kind in ("value", "trend", "compare"):
        said = {int(y) for y in YEAR.findall(question)}
        start = min([lo for lo, _ in spans] + list(said))
        end = max([hi for _, hi in spans] + list(said))
        if kind != "trend":
            fix("type", "trend", "연대는 기간")
            kind = "trend"
        if parsed.get("start_year") != start:
            fix("start_year", start, "질문의 연대")
        if parsed.get("end_year") != end:
            fix("end_year", end, "질문의 연대")
        if parsed.get("year"):
            fix("year", None, "질문의 연대")
    born = slots.birth_years(question) - {int(y) for y in YEAR.findall(question)}
    if indicator_correction._about_births(parsed):
        born = set()  # 출생 지표는 '년생'의 연도가 조회 연도 (지우지 않는다)
    born_keys = [k for k in ("year", "start_year", "end_year") if parsed.get(k) in born]
    for key in born_keys:
        fix(key, None, "'년생'은 출생 연도 → 자료 마지막 해")
    if (
        not by_region_change
        and not born_keys
        and not has_abs_year
        and not patterns._says_year(question)
        and parsed.get("year")
    ):
        fix("year", None, "연도를 말하지 않음 → 자료 마지막 해")

    regions = parsed.get("regions") or []
    if len(regions) > 1:
        if parsed.get("type") == "value" and parsed.get("aggregate") != "sum":
            fix("type", "compare", "지역이 여럿인데 합계를 묻지 않음")
        elif (
            parsed.get("type") == "compare"
            and parsed.get("aggregate") == "sum"
            and not parsed.get("group")
        ):
            fix("type", "value", "여러 지역의 합계를 물음")
        elif parsed.get("type") == "compare" and _over_period(question, parsed):
            fix("type", "trend", "기간 동안 여러 지역을 견줌")


def correct_months(question, parsed, mref, fix):
    if mref and "y0" in mref and parsed.get("type") in ("value", "trend", "compare"):
        fix("type", "value", "시작 연월부터 종료 연월까지의 합계")
        fix("start_year", mref["y0"], "질문의 시작 연월")
        fix("end_year", mref["y1"], "질문의 종료 연월")
        fix("year", mref["y1"], "질문의 종료 연월")
        fix("months", [mref["m0"], mref["m1"]], "질문의 월 범위")
        parsed["dated_months"] = True
        parsed.pop("months_each", None)
        parsed.setdefault("asked", {})["latest"] = False
        _stock_months(parsed, fix)
        return
    many_regions = len(parsed.get("regions") or []) > 1
    # 묶음마다 달을 정했으면 ('2020년 3월 서울 … 2025년 5월 부산') 질문 전체의 달로 다시 읽지 않는다
    pair_months = any(len(p) > 2 for p in parsed.get("pairs") or [])
    if parsed.get("months") and (parsed.get("type") != "value" or many_regions):
        fix("months_each", [list(parsed["months"][:2])], "달 범위를 지역 비교 · 순위에도")
        parsed["months"] = None
    each = (
        []
        if pair_months
        else computing.months_asked(question) or computing._month_ends(question, parsed)
    )
    if not parsed.get("months") and each and computing._month_points_ok(question, parsed):
        parsed["months_each"] = each
        if len(each) > 1 and many_regions:
            if parsed.get("type") != "compare":
                fix("type", "compare", "달마다 지역끼리 견줌")
        elif len(each) > 1 and parsed.get("type") in ("compare", "trend"):
            fix("type", "value", "달마다 값 (달끼리 견줌)")
        elif many_regions and parsed.get("type") == "value":
            fix("type", "compare", "여러 지역의 달 값")
        elif parsed.get("type") == "trend" and not parsed.get("start_year"):
            fix("type", "value", "한 해의 달")
    _stock_months(parsed, fix)
