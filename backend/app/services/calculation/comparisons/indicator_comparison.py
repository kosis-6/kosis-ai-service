"""여러 지표의 조회 범위를 맞춰 나란히 비교한다."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter

from app.agent import plan
from app.services import qa
from app.services.calculation import cross_indicator, multi_indicator
from app.services.calculation.comparisons import cross_request
from app.services.language.josa import josa
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

TOP_REGION_OF = re.compile(
    r"(가장|제일)\s*(많|높|적|낮|큰|작)\S*\s*(시도|시군구|지역|도시|시|군|구|곳|동네)\S*?\s*의"
)


# 하나를 고르는 말: filter_then_lookup 은 거르는 지표 1위(또는 꼴찌) 지역 하나를 고른다
PICK_ONE = re.compile(r"가장|제일|최고|최저|최대|최소|1\s*위|꼴찌")


def _ok(res: dict | None) -> bool:
    return bool(
        res and res.get("status") == "ok" and not res.get("clarification") and res.get("result")
    )


def says_age(text: str) -> bool:
    from app.services.language import agegroup

    return bool(qa.extract_ages(text) or agegroup.resolve(text))


def without_unsaid_age(parsed: dict, phrase: str) -> dict:
    if says_age(phrase) or not (parsed.get("ages") or parsed.get("age_group")):
        return parsed
    return {**parsed, "ages": None, "age_group": None, "age_note": None}


def target_parsed(parsed: dict, target: dict, kind: str | None = None) -> dict:
    span = target.get("span") or target.get("question") or ""
    # 계획의 dict(사전 지표 이름)가 있으면 그것으로. "젊은 사람 대비 노인 부담"처럼 구절로는
    # 사전에 못 잇지만 계획이 search를 '노년부양비'로 쓴 경우
    name = target.get("dict") or indicators.canonical_name(span)
    operand_year = target.get("operand_year")
    if not name and operand_year:
        name = plan.dict_name(plan._bare_span(span))
    if (
        not name
        and not target.get("span")
        and indicators.spec(parsed.get("indicator") or "")
        and parsed.get("grounded") is not False
        and not parsed.get("unsupported")
    ):
        # 지표가 하나인 질문은 지표 구절(span)이 없어 질문 전체가 이름이 된다. 그 지표는 질문
        # 이해가 읽은 사전 지표다 ('고령인구 비율이 전국보다 높은 시도는?' → 고령인구 비율).
        # 질문 이해가 근거 없다고 본 사전 지표('3인가구 인구'의 총인구)는 쓰지 않는다
        name = parsed["indicator"]
    name = name or span
    q = {
        **parsed,
        "indicator": name,
        "term": span,
        "indicators": None,
        "cross": None,
        "dynamic_spec": None,
        "grounded": None,
        # 질문 전체 해석이 '지원하지 않는 지표'로 끝났어도(unsupported) 이 지표는 따로 본다: 그대로
        # 두면 qa._compute 가 사전 지표(총인구)를 무시하고 unknown_indicator 를 낸다
        "unsupported": None,
    }
    if target.get("unsaid_age"):
        q.update(ages=None, age_group=None, age_note=None)
    k = kind or parsed.get("type")
    if k == "compare" and len(parsed.get("regions") or []) <= 1:
        k = "value"
    q["type"] = k if k in multi_indicator.KINDS else "value"
    if operand_year:
        q.update(
            year=operand_year,
            start_year=None,
            end_year=None,
            pairs=None,
            time_refs=None,
            asked={**(q.get("asked") or {}), "latest": False},
        )
    return q


async def _one(question: str, parsed: dict, found: dict, target: dict, kind: str | None = None):
    sub: dict = {"dynamic": []}
    p = target_parsed(parsed, target, kind)
    asked = target.get("question") or question
    try:
        if indicators.spec(p["indicator"]) is not None:
            sub["by"] = "dictionary"
            res = await qa.answer(p, sub, asked)
        else:
            sub["by"] = "dynamic"
            res = await dynamic_indicator.cached_answer(asked, p, sub)
            if res is None:
                res = await dynamic_indicator._compute_target(
                    asked, p, found, target, sub, multi=True
                )
    except Exception:
        multi_indicator.logger.exception("지표 하나 계산 실패: %s", target.get("span"))
        res = None
    return res, sub


async def _all(question, parsed, found, targets, kind=None):
    targets = _told_apart(question, targets)
    return await asyncio.gather(
        *(multi_indicator._one(question, parsed, found, t, kind) for t in targets)
    )


def _told_apart(question: str, targets: list[dict]) -> list[dict]:
    """계획이 지표 여럿을 같은 검색 문장으로 바꿔 쓰면('서울 반려동물 양육 가구 현황' 둘) 그
    문장으로는 지표를 가르지 못해 같은 칸을 계산한다. 그 지표들은 질문에서 그 지표를 말한 부분
    ('강아지 키우는 집')으로 계산한다"""
    said = Counter(t.get("question") for t in targets)
    return [
        {
            **t,
            "question": qa.measure_question(question, t["span"]),
            "candidates": _own_tables_first(t),
        }
        if t.get("span") and said[t.get("question")] > 1
        else t
        for t in targets
    ]


def _own_tables_first(target: dict) -> list[dict]:
    """같은 검색 문장으로 찾아 지표마다 후보가 같으면, 제목에 그 지표 이름(동의어 포함)이 있는
    표를 앞에 둔다 ('외국인 신부' → '외국인 아내의 국적별 혼인', '외국인 신랑' → '외국인 남편의 …').
    그러지 않으면 두 지표가 같은 1위 표의 같은 칸으로 계산된다"""
    cands = list(target.get("candidates") or [])
    span = target.get("span") or ""
    return sorted(
        cands, key=lambda c: not dynamic_indicator.term_in_title(span, c.get("tbl_nm") or "")
    )


def _span(target: dict) -> str:
    return target.get("span") or target.get("question") or "그 지표"


def _record(trace: dict, targets: list[dict], outcomes) -> None:
    trace["multi"]["targets"] = [
        {"span": _span(t), "by": sub.get("by"), "status": (res or {}).get("status")}
        for t, (res, sub) in zip(targets, outcomes, strict=True)
    ]
    for _, (_, sub) in zip(targets, outcomes, strict=True):
        trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])


def _missed_note(target: dict) -> str:
    if message := target.get("failure_message"):
        return f"{_span(target)} 항목은 {message}"
    cands = target.get("candidates") or []
    where = f" ('{cands[0].get('tbl_nm')}' 표에서 확인할 수 있습니다)" if cands else ""
    return f"{josa(_span(target), '은는')} 통계표에서 바로 계산하지 못했습니다{where}"


def _response(parsed: dict, result: dict, trace: dict, notes=(), names=()):
    lines = [f"{qa.summary(result)}\n\n{qa.render(result)}".strip()]
    lines += [f"※ {n}" for n in notes if n]
    answered = {**parsed, "indicators": list(names) or parsed.get("indicators")}
    if result.get("status") == "ok" and answered.get("type") not in multi_indicator.KINDS:
        # 질문 이해가 값 질문으로 읽지 못했어도(other) 지표마다 값을 답했다: 이어 묻는 말
        # ('서울은?')이 이 조건을 바꿔 다시 계산할 수 있게 값 질문으로 남긴다
        answered["type"] = "value"
    return {
        "status": result.get("status"),
        "answer": "\n".join(lines),
        "parsed": answered,
        "result": result,
        "sources": qa.sources(result),
        "trace": trace,
    }


def _cell_key(result: dict) -> str | None:
    cell = result.get("source_cell")
    return json.dumps(cell, ensure_ascii=False, sort_keys=True, default=str) if cell else None


def _distinct_cells(ok: list, failed: list) -> tuple[list, list]:
    """서로 다른 지표가 같은 칸으로 계산됐으면 뒤의 것은 그 지표의 조건을 놓친 계산이다.
    같은 값을 두 지표의 답으로 내지 않고 계산하지 못한 지표로 둔다"""
    seen: dict[str, str] = {}
    kept, same = [], []
    for t, r in ok:
        key = _cell_key(r.get("result") or {})
        if key and key in seen:
            message = f"'{seen[key]}' 항목과 같은 칸으로 계산돼 따로 구하지 못했습니다"
            same.append({**t, "failure_message": message})
            continue
        if key:
            seen[key] = _span(t)
        kept.append((t, r))
    return kept, [*failed, *same]


def _side_by_side(parsed, ok, failed, trace, notes=()):
    ok, failed = _distinct_cells(ok, failed)
    parts = [r["result"] for _, r in ok]
    first = parts[0]
    result = {
        **{k: first[k] for k in ("source", "basis", "tbl_id", "url") if k in first},
        "status": "ok",
        "split": parts,
        "split_by": "indicator",
    }
    if len(parts) == 1:
        result = parts[0]
    if failed:
        # 계산하지 못해 답 끝에 밝힌 지표: 판정이 그 지표가 빠졌다고 걸고 다시 계산도 못 하면
        # 밝힌 답을 그대로 낸다 (ask_session._loop_end)
        result = {**result, "missed": [_span(t) for t in failed]}
    notes = [*notes, *(_missed_note(t) for t in failed)]
    # 지표마다의 조건은 이번에 계산한 답에서만 남긴다: 넘겨받은 parsed 에 남은 것은 앞 턴의
    # 조건일 수 있어 새로 계산한 표 조건을 덮는다
    parsed = {k: v for k, v in parsed.items() if k != "measure_conditions"}
    if len(parts) > 1:
        # 비교 한 줄("A가 B보다 N명 많습니다") · 기준 차이 안내를 결과에도 남긴다: 답 판정은 결과만
        # 보므로 답 글에만 있으면 "비교해야 함"으로 막는다
        result["notes"] = [n for n in notes if n]
        # 지표마다 계산한 조건(표 · 칸)을 남긴다: 이어 묻는 말('서울은?')이 지표마다 다시 계산한다.
        # 표에서 계산한 지표가 하나라도 섞이면 남긴다 (표 지표는 이름만으로 다시 찾지 못한다)
        measures = {_span(t): r["parsed"] for t, r in ok if r.get("parsed")}
        if any(m.get("dynamic_spec") for m in measures.values()):
            parsed["measure_conditions"] = measures
    return _response(parsed, result, trace, notes, [_span(t) for t, _ in ok])


def side_by_side(
    question: str,
    parsed: dict,
    answers: list[tuple[str, dict]],
    trace: dict,
    *,
    allow_partial=False,
):
    ok, failed = [], []
    for span, res in answers:
        if _ok(res):
            ok.append(({"span": span}, res))
        elif allow_partial:
            tables = (res or {}).get("tables") or {}
            failed.append(
                {
                    "span": span,
                    "candidates": tables.get("recommendations") or [],
                    "failure_message": res.get("answer")
                    if res.get("status") == "rate_limited"
                    else None,
                }
            )
    if not ok or (len(ok) < 2 and not allow_partial):
        return None

    def place(item):
        at = question.replace(" ", "").find(item[0]["span"].replace(" ", ""))
        return at if at >= 0 else len(question)

    ok.sort(key=place)
    trace["multi"] = {"op": "none", "targets": [{"span": t["span"]} for t, _ in ok]}
    return _side_by_side(parsed, ok, failed, trace)


def _value(res: dict) -> dict | None:
    r = (res or {}).get("result") or {}
    return r if "value" in r and r.get("value") is not None else None


# 값을 나란히 놓거나 서로 계산하는 합치기 (시점을 먼저 맞춘다)
ALIGN_OPS = ("none", "compare", "diff", "ratio", "sum", "which_larger")


def common_year(question: str, parsed: dict, ok) -> int | None:
    if any(parsed.get(k) for k in ("year", "start_year", "end_year")) or qa._says_year(question):
        return None
    rows = [_value(r) for _, r in ok]
    if len(rows) < 2 or not all(rows) or not all(r.get("year") for r in rows):
        return None
    if len({(r["year"], r.get("as_of")) for r in rows}) <= 1:
        return None
    year = min(r["year"] for r in rows)
    if any(r.get("as_of") for r in rows):
        year = min(year, indicators._data_years()[1])
    return year


async def _aligned(question: str, parsed: dict, found: dict, ok, year: int):
    asked = {**(parsed.get("asked") or {}), "latest": False}
    targets = [
        {**t, "conditions": {**(t.get("conditions") or {}), "year": year, "year_end": None}}
        for t, _ in ok
    ]
    outcomes = await _all(question, {**parsed, "year": year, "asked": asked}, found, targets)
    redo = [(t, r) for (t, _), (r, _) in zip(ok, outcomes, strict=True)]
    for _, r in redo:
        row = _value(r) if _ok(r) else None
        if not row or row.get("year") != year or row.get("as_of"):
            return None
    return redo


def _basis_gap(ok) -> str | None:
    for i, (ta, ra) in enumerate(ok):
        for tb, rb in ok[i + 1 :]:
            gap = cross_indicator.basis_gap(ra["result"], rb["result"], _span(ta), _span(tb))
            if gap:
                return gap
    return None


def _larger(ok) -> dict | None:
    """which_larger: 두 값 중 큰 쪽 · 차이 · 몇 배 (단위 · 연도가 같을 때만)"""
    if len(ok) != 2:
        return None
    (ta, ra), (tb, rb) = ok
    a, b = _value(ra), _value(rb)
    if not a or not b or a.get("unit") != b.get("unit") or a.get("year") != b.get("year"):
        return None
    if a["value"] == b["value"]:
        line = f"{josa(_span(ta), '과와')} {josa(_span(tb), '이가')} 같습니다"
        return {"larger": None, "gap": 0, "line": line}
    (big, hi), (small, lo) = ((ta, a), (tb, b)) if a["value"] > b["value"] else ((tb, b), (ta, a))
    gap = hi["value"] - lo["value"]
    gap_text = f"{gap:,}" if float(gap).is_integer() else f"{round(gap, 2):,}"
    ratio = round(hi["value"] / lo["value"], 2) if lo["value"] else None
    times = f", {ratio}배" if ratio else ""
    return {
        "larger": _span(big),
        "smaller": _span(small),
        "gap": gap,
        "ratio": ratio,
        "line": f"{josa(_span(big), '이가')} {_span(small)}보다 많습니다 "
        f"(차이 {gap_text}{hi.get('unit') or ''}{times})",
    }


def _compare_line(ok) -> str | None:
    if len(ok) != 2:
        return None
    (ta, ra), (tb, rb) = ok
    a, b = _value(ra), _value(rb)
    if not a or not b or a.get("unit") != b.get("unit") or a.get("year") != b.get("year"):
        return None
    gap = a["value"] - b["value"]
    more, less = (_span(ta), _span(tb)) if gap >= 0 else (_span(tb), _span(ta))
    gap = abs(gap)
    text = f"{gap:,}" if float(gap).is_integer() else f"{round(gap, 2):,}"
    return f"{josa(more, '이가')} {less}보다 {text}{a.get('unit') or ''} 많습니다"


def ratio_order(question: str, ta: dict, tb: dict, combine: dict) -> tuple[bool, str]:
    text = indicators._norm(question)
    sa, sb = indicators._norm(_span(ta)), indicators._norm(_span(tb))
    ia, ib = text.find(sa), text.find(sb)
    if sa and sb and sa != sb and ia >= 0 and ib >= 0:
        (first, f_end), (second, s_start, s_end) = (
            ((ta, ia + len(sa)), (tb, ib, ib + len(sb)))
            if ia < ib
            else ((tb, ib + len(sb)), (ta, ia, ia + len(sa)))
        )
        if s_start >= f_end:
            between, after = text[f_end:s_start], text[s_end:]
            if cross_request.SUBJECT.match(between) and cross_request.TIMES_AFTER.match(after):
                return first is ta, "rule"
            if (
                cross_request.PER.match(between)
                or cross_request.VERSUS.match(between)
                or (cross_request.WITHIN.match(between) and cross_request.RATE_AFTER.match(after))
            ):
                return second is ta, "rule"
    num, den = (combine or {}).get("num"), (combine or {}).get("den")
    spans = {_span(ta), _span(tb)}
    if num and den and num != den and {num, den} == spans:
        return num == _span(ta), "plan"
    return False, "default"
