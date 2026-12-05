from __future__ import annotations

import asyncio
import re

from app.core.config import get_settings
from app.services import qa
from app.services.ask import ask_session, rephrase
from app.services.ask.answers import turn_answer, turn_answer_merge, turn_table_values
from app.services.ask.followups import turn_subject
from app.services.ask.turns import turn_request_kinds, turn_summary
from app.services.calculation import cross_indicator, region_share
from app.services.calculation.plans import bound_answer
from app.services.observability import flow
from app.services.retrieval import table_guide
from app.services.review import substitute
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator


async def _off_domain(question: str) -> dict | None:
    """인구 통계에 없는 주제면 표를 찾지 않고 바로 답한 거절."""
    if refused := await table_guide.off_domain_early(question):
        why = "인구 통계에 없는 주제 (질문 이해 전에 거절)"
        flow.add("범위 검사", refused.get("status"), why)
        refused["request_type"], refused["question"] = turn_request_kinds.NEW, question
    return refused


def _says_statistics(question: str) -> bool:
    """볼 통계를 스스로 분명히 말했나."""
    return rephrase.plain(question) or turn_subject.wants_other_statistics(question)


async def _find_tables(question: str, state: dict | None, user_id: int | None):
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    found = await table_guide.find_tables(question, sid, None, user_id)
    res = table_guide.tables_answer(found)
    res.update(question=question, request_type=turn_request_kinds.NEW, search_session=sid)
    return res, {}, None


async def _movement_tables(question: str, user_id: int | None, told: str | None = None):
    sid = table_guide.new_search_session()
    found = await table_guide.find_tables(question, sid, None, user_id)
    res = table_guide.tables_answer(found)
    res.update(question=question, request_type=turn_request_kinds.REPLY, search_session=sid)
    return res, {}, " ".join(filter(None, [told, "수치로 답하지 못해 통계표를 찾았습니다."]))


async def _compute_tables(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    if get_settings().plan_binding == "on" and bound_answer.eligible(parsed, found):
        return await bound_answer.answer(question, parsed, found, trace)
    return await dynamic_indicator.compute_from_handoff(question, parsed, found, trace)


async def _attach_tables(res: dict, state: dict | None, question: str, user_id: int | None) -> None:
    if res.get("tables") is not None or res.get("request_type") in (
        turn_request_kinds.CHART,
        turn_request_kinds.SUMMARY,
        turn_request_kinds.REPORT,
        ask_session.DETAIL,
        ask_session.SOURCE,
        turn_request_kinds.UNCLEAR,
        ask_session.CHAT,
    ):
        return
    asked = res.get("question") or question
    searched = res.get("search_question") or asked
    if (res.get("trace") or {}).get("plan_handoff"):
        if res.get("status") == "ok":
            await ask_session._attach_cards(res, asked)
        return
    if res.get("status") == qa.CROSS_DYNAMIC:
        if await turn_table_values._cross_dynamic(res, state, asked, user_id):
            return
        res["status"] = "unknown_indicator"
    if (res.get("status") in table_guide.SEARCH_INSTEAD or turn_table_values.ungrounded(res)) and (
        await _share_from_tables(res, asked, user_id)
    ):
        return
    if res.get("status") in table_guide.SEARCH_INSTEAD:
        sid = (state or {}).get("search_session") or table_guide.new_search_session()
        kind, trace, parsed = res.get("request_type"), res.get("trace") or {}, res.get("parsed")
        computed = None
        if get_settings().plan_binding != "on":
            computed = await dynamic_indicator.cached_answer(searched, parsed or {}, trace)
        if computed is not None:
            await turn_answer_merge._replace_answer(
                res, computed, asked, sid=sid, chart="unless_clarify"
            )
            return
        try:
            found = await table_guide.find_tables(searched, sid, None, user_id)
        except Exception:
            ask_session.logger.exception("통계표 찾기 실패")
            return
        try:
            computed = await _compute_tables(searched, parsed or {}, found, trace)
        except Exception:
            ask_session.logger.exception("동적 지표 계산 실패")
            computed = None
        if computed is not None:
            await turn_answer_merge._replace_answer(res, computed, asked, sid=sid)
            return
        res.clear()
        try:
            pair = (
                None
                if (parsed or {}).get("scoped_age_ratio")
                else cross_indicator.detect_partial(asked, both=True)
            )
        except Exception:
            ask_session.logger.exception("두 값 나누기 감지 실패")
            pair = None
        if pair is not None:
            if pair.dynamic == "both":
                two = {"parsed": {**(parsed or {}), "cross": pair.as_dict()}, "trace": trace}
                two["request_type"] = kind
                if (
                    await turn_table_values._cross_dynamic(two, state, asked, user_id)
                    and two.get("status") == "ok"
                ):
                    res.update(two)
                    return
        res.update(table_guide.tables_answer(found, {"parsed": parsed or {}}))
        res["request_type"], res["question"], res["trace"] = kind, asked, trace or {}
        res["search_session"] = sid
        return
    if await turn_answer_merge._fill_asked(res, state, asked, user_id):
        return
    if turn_table_values.ungrounded(res) and await turn_table_values._dynamic_instead(
        res, state, asked, user_id
    ):
        return
    if _tables_first(res) and await _table_for_asked_year(res, state, asked, user_id, searched):
        return
    if searchable_after(res) and await ask_session._search_after(
        res, state, asked, user_id, searched
    ):
        return
    await ask_session._attach_cards(res, asked)


async def _share_from_tables(res: dict, asked: str, user_id: int | None) -> bool:
    """사전에 없는 대상이 한 지역에서 차지하는 비중: 통계표에서 지역마다 수를 내어 나눈다.

    내지 못하면 False (하던 대로 표를 찾는다).
    """
    parsed = res.get("parsed") or {}
    plain = await asyncio.to_thread(region_share.as_count, asked, parsed)
    if plain is None:
        return False
    question, counted, share = plain
    trace: dict = {}
    try:
        sid = table_guide.new_search_session()
        found = await table_guide.find_tables(question, sid, None, user_id)
        computed = await dynamic_indicator.compute_from_handoff(question, counted, found, trace)
        result = (computed or {}).get("result") or {}
        leaves = qa._leaves(result)
        of = [await asyncio.to_thread(region_share.of_values, x, share) for x in leaves]
        shared = next(filter(None, of), None)
    except Exception:
        ask_session.logger.exception("통계표 값으로 지역 비중 계산 실패")
        return False
    if shared is None:
        flow.add("지역 비중", "못 함", question)
        return False
    flow.add("지역 비중", "ok", f"{question} → {shared['indicator']}")
    answer = f"{qa.summary(shared)}\n\n{qa.render(shared)}".strip()
    shown = dict(computed.get("parsed") or counted)
    if len(names := shown.get("indicators") or []) > (at := of.index(shared)):
        shown = dict((shown.get("measure_conditions") or {}).get(names[at]) or shown)
        shown["indicators"] = None
    shown["region_share"] = share
    shown["type"] = "compare" if len(share["parts"]) > 1 else "value"
    shown["regions"] = [m for p in share["parts"] for m in p["members"]]
    new = {**computed, "answer": answer, "result": shared, "parsed": shown, "trace": trace}
    await turn_answer_merge._replace_answer(
        res, {**new, "sources": qa.sources(shared)}, asked, sid=sid
    )
    return True


def _tables_first(res: dict) -> bool:
    """사전의 대안 답보다 통계표를 먼저 찾아볼 답인지 본다.

    연도 대안(수록 기간 전이라 첫해로 답함)이나 연령 구간 대안이 해당한다.
    """
    cc = substitute.common_change(res.get("result")) or {}
    return bool(cc.get("tables_first")) and (
        res.get("request_type") == turn_request_kinds.REPLY or turn_answer.uses_question_lookup(res)
    )


async def _table_for_asked_year(
    res: dict, state: dict | None, asked: str, user_id: int | None, searched: str | None = None
) -> bool:
    """물은 해 · 연령 구간의 값을 통계표에서 계산하면 그 답으로 바꾼다.

    못 하면 사전 대안을 그대로 둔다 (통계표 목록 안내로 바꾸지 않는다: 값으로 답할 수 있으면 값이
    낫다).
    """
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    trace = res.setdefault("trace", {})
    cc = substitute.common_change(res.get("result")) or {}
    parsed = {**(res.get("parsed") or {}), **(cc.get("asked") or {})}
    try:
        found = await table_guide.find_tables(searched or asked, sid, None, user_id)
        computed = await _compute_tables(searched or asked, parsed, found, trace)
    except Exception:
        ask_session.logger.exception("대안 답변 전 통계표 찾기 · 계산 실패 → 대안 그대로")
        return False
    if computed and (computed.get("result") or {}).get("plan_reason"):
        await turn_answer_merge._replace_answer(res, computed, asked, sid=sid, chart="if_ok")
        return True
    if not computed or computed.get("status") != "ok" or computed.get("clarification"):
        flow.add("대안 답변", "표 먼저", f"{cc.get('from')} 값을 통계표에서 못 냄 → 대안 그대로")
        return False
    if other := _other_dictionary_indicator(parsed.get("indicator"), computed):
        flow.add("대안 답변", "표 먼저", f"통계표 값이 다른 지표({other}) → 대안 그대로")
        return False
    flow.add("대안 답변", "표 먼저", f"{cc.get('from')} 값이 있는 통계표로 답함 (대안 버림)")
    trace["replaced"] = {
        "indicator": parsed.get("indicator"),
        "answer": turn_summary.lead(res.get("answer") or ""),
        "by": "tables_first",
        "reason": "changed_condition",
    }
    await turn_answer_merge._replace_answer(res, computed, asked, sid=sid)
    return True


def searchable_after(res: dict) -> bool:
    result = res.get("result") or {}
    kind, status = res.get("request_type"), res.get("status")
    if result.get("final"):
        return False
    if (
        status == "out_of_range"
        and (res.get("parsed") or {}).get("year") == ask_session.date.today().year
    ):
        return False
    if (
        kind == turn_request_kinds.CHANGE
        and res.get("search_question")
        and (
            status == "out_of_range"
            or (
                status in ask_session.REGION_RETRY_STATUSES
                and (res.get("parsed") or {}).get("dynamic_spec")
            )
        )
    ):
        return True
    question_lookup = kind == turn_request_kinds.REPLY or turn_answer.uses_question_lookup(res)
    if status == "unknown_region" and question_lookup and _asks_town(res):
        return True
    return (
        status in table_guide.SEARCH_AFTER
        and question_lookup
        and not (result.get("suggestion") or {}).get("status") == "ok"
    )


TOWN_NAME = re.compile(r"^[가-힣0-9]{1,8}(?:읍|면|동|가)$")


def _asks_town(res: dict) -> bool:
    """질문의 지역이 읍면동 이름 꼴인가 ('조치원읍' · '역삼1동')."""
    regions = (res.get("parsed") or {}).get("regions") or []
    return any(TOWN_NAME.match(str(r).split()[-1]) for r in regions if r)


def _year_found_elsewhere(res: dict, found: dict, asked: str = "") -> str | None:
    result = res.get("result") or {}
    if res.get("status") != "out_of_range" or found.get("status") not in ("ok", "partial_match"):
        return None
    targets = (found.get("handoff") or {}).get("targets") or []
    if len(targets) != 1:
        return None
    picked = next(
        (
            c
            for c in targets[0].get("candidates") or []
            if (c.get("review") or {}).get("match") in ("exact", "partial")
        ),
        None,
    )
    if not picked or (picked.get("checks") or {}).get("year") is not True:
        return None
    if asked and dynamic_indicator.other_population(asked, picked.get("tbl_id") or ""):
        return None
    name = (res.get("parsed") or {}).get("indicator") or result.get("indicator")
    span = result.get("available_years") or []
    asked = result.get("asked_year")
    when = f"{asked}년 자료는" if isinstance(asked, int) else "질문한 기간의 자료는"
    if not name or len(span) != 2:
        return f"{when} 아래 통계표에 있습니다."
    have = f"기본 통계의 {name} 자료는 {span[0]}~{span[1]}년만 있지만"
    return f"{have}, {when} 아래 통계표에 있습니다."


def _other_dictionary_indicator(asked: str | None, computed: dict) -> str | None:
    """통계표로 계산한 답의 이름이 물은 사전 지표와 다른 사전 지표를 가리키면 그 이름.

    이름이 사전에 없으면(표의 칸 이름) 다르다고 볼 근거가 없어 None.
    """
    want = indicators.canonical_name(asked or "")
    got = str((computed.get("result") or {}).get("indicator") or "")
    named = {name for *_, name in indicators.find_in_text(got)}
    if not want or not named or want in named:
        return None
    return ", ".join(sorted(named))


async def _search_after(
    res: dict, state: dict | None, asked: str, user_id: int | None, searched: str | None = None
) -> bool:
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    trace = res.setdefault("trace", {})
    parsed = res.get("parsed") or {}
    try:
        found = await table_guide.find_tables(searched or asked, sid, None, user_id)
        computed = await _compute_tables(searched or asked, parsed, found, trace)
        pairs = parsed.get("pairs") or []
        if (
            parsed.get("aggregate") == "sum"
            and len(pairs) > 1
            and (computed or {}).get("status") == "ok"
            and (computed.get("result") or {}).get("pairs") != pairs
        ):
            computed = None
    except Exception:
        ask_session.logger.exception("사전에 자료가 없는 지표의 통계표 찾기 · 계산 실패")
        return False
    trace["search_after"] = {
        "status": res.get("status"),
        "found": found.get("status"),
        "computed": (computed or {}).get("status"),
    }
    if computed and (computed.get("result") or {}).get("plan_reason"):
        await turn_answer_merge._replace_answer(res, computed, asked, sid=sid, chart="if_ok")
        return True
    if computed is None or (computed.get("status") != "ok" and not computed.get("clarification")):
        recs = found.get("recommendations") or []
        if (head := _year_found_elsewhere(res, found, searched or asked)) is not None:
            trace["replaced"] = {
                "indicator": parsed.get("indicator"),
                "answer": turn_summary.lead(res.get("answer") or ""),
                "by": ask_session.TABLES,
                "reason": res.get("status"),
            }
            tables = table_guide.tables_answer(found, {"parsed": parsed})
            turn_answer_merge._swap_answer(res, tables, asked, sid=sid, trace=trace)
            res["answer"] = f"{head}\n{res['answer']}"
            return True
        if found.get("status") in ("ok", "partial_match") and recs:
            res["tables"] = {"status": "ok", "recommendations": recs}
            res["search_session"] = sid
            return True
        return False
    trace["replaced"] = {
        "indicator": parsed.get("indicator"),
        "answer": turn_summary.lead(res.get("answer") or ""),
        "by": computed.get("status"),
        "reason": res.get("status"),
    }
    await turn_answer_merge._replace_answer(
        res, computed, asked, sid=sid, chart="unless_clarify", cards="unless_clarify"
    )
    return True
