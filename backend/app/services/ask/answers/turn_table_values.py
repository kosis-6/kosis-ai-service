"""같은 표나 다른 표에서 추가 조건에 맞는 값을 조회한다."""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool

from app.services import qa
from app.services.ask import ask_session
from app.services.ask.answers import turn_answer_merge
from app.services.ask.turns import turn_request_kinds, turn_summary
from app.services.calculation import cross_indicator, multi_indicator
from app.services.observability import flow
from app.services.retrieval import table_guide
from app.services.review import substitute
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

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
        ask_session.logger.exception("두 값 나누기: 사전에 없는 쪽 계산 실패 (%s)", phrase)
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
            ask_session.logger.exception("두 값 나누기: 같은 표에서 찾기 실패 (%s)", tbl_id)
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
            ask_session.logger.exception("두 값 나누기: 표의 칸 이름 읽기 실패 (%s)", tbl_id)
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
            if not got[side].get("as_of"):
                # 연간 표와 맞출 때 사전 쪽을 최신 월로 다시 돌리지 않는다.
                q["asked"] = {k: v for k, v in (q.get("asked") or {}).items() if k != "latest"}
    for side in ("num", "den"):
        if side in got:
            continue
        known = {
            **multi_indicator.without_unsaid_age(q, sides[side]),
            "indicator": sides[side],
            "term": sides[side],
        }
        if kind == "rank":
            known["top"] = None
        try:
            got[side] = await run_in_threadpool(qa.compute, known)
        except Exception:
            ask_session.logger.exception("두 값 나누기: 사전 쪽 계산 실패")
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
    await turn_answer_merge._replace_answer(
        res, new, asked, sid=sid, chart="if_ok", cards="if_ok", trace=trace
    )
    return True


def ungrounded(res: dict) -> bool:
    parsed = res.get("parsed") or {}
    return (
        res.get("status") in turn_answer_merge.DICTIONARY_ANSWERED
        and res.get("request_type") == turn_request_kinds.NEW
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
    if parsed.get("rank_axis") and (axis := await ask_session._axis_rank(asked, parsed, trace)):
        await turn_answer_merge._replace_answer(res, axis, asked, sid=sid)
        return True
    if parsed.get("also_asked") and res.get("status") == "ok":
        return await turn_answer_merge._with_also_asked(res, parsed, asked, sid, user_id, trace)
    try:
        computed = await dynamic_indicator.cached_answer(asked, parsed, trace)
        if computed is None:
            found = await table_guide.find_tables(asked, sid, None, user_id)
            computed = await dynamic_indicator.compute_from_handoff(asked, parsed, found, trace)
    except Exception:
        ask_session.logger.exception("근거 없는 지표의 바로 계산 실패")
        return False
    if computed is None and found is None:
        return False
    handed_off = bool(parsed.get("gate_reasons"))
    if (
        res.get("status") == "ok"
        and not handed_off
        and (same := turn_answer_merge._same_dictionary_table(parsed, computed, found))
    ):
        trace["dynamic_kept"] = {"indicator": parsed.get("indicator"), "tbl_id": same}
        return False
    if res.get("status") == "ok" and turn_answer_merge.same_number(
        res.get("result"), (computed or {}).get("result")
    ):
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
        "answer": turn_summary.lead(res.get("answer") or ""),
        "by": (computed or {}).get("status") or "tables",
    }
    if computed is not None:
        await turn_answer_merge._replace_answer(
            res, computed, asked, sid=sid, chart="unless_clarify", cards="unless_clarify"
        )
    else:
        tables = table_guide.tables_answer(found, {"parsed": parsed})
        turn_answer_merge._swap_answer(res, tables, asked, sid=sid, trace=trace)
    return True


def _exact_over_alternative(res: dict, computed: dict | None) -> bool:
    """사전 답은 물은 조건 그대로 값을 냈는데 다른 표는 조건을 바꿔서야(대안 답변) 값을 냈는가.
    그러면 사전 답을 둔다 ('중년층 인구': 사전 40~64세 값 · 표 40~59세 대안).
    물은 칸이 아닌 다른 칸('혼인 귀화자' → 귀화자 전체)이나 다른 사람들('장애인 인구' → 총인구)의
    사전 값은 물은 조건 그대로가 아니다"""
    parsed = res.get("parsed") or {}
    return (
        res.get("status") == "ok"
        and not parsed.get("other_cell")
        and parsed.get("ungrounded_by") != qa.correction.OTHER_PEOPLE_ASKED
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
    if status == "out_of_range" and isinstance(year, int) and year > ask_session.date.today().year:
        return status
    return None
