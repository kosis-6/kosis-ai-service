from __future__ import annotations

import asyncio
import math
import re
from typing import Any

from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.services import qa
from app.services.ask import ask_session, question_clarify, rephrase
from app.services.ask import conditions as ask_conditions
from app.services.ask.answers import turn_household, turn_search
from app.services.ask.followups import turn_inheritance
from app.services.ask.turns import turn_request_kinds, turn_summary
from app.services.calculation import multi_indicator
from app.services.calculation.plans import bound_answer
from app.services.llm import prefetch
from app.services.llm.hcx_client import HcxError
from app.services.observability import flow
from app.services.presentation import charts
from app.services.qa import asked as asked_mod
from app.services.retrieval import table_guide
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator


async def _answer(conditions: dict, trace: dict | None = None, question: str = "") -> dict:
    """조건으로 사전 답을 계산하고 차트를 붙인다.

    질문을 주면 사전 게이트도 거친다(qa.answer).
    """
    trace = trace if trace is not None else {}
    res = await (
        qa.answer(conditions, trace, question) if question else qa.answer(conditions, trace)
    )
    res["chart"] = charts.build(res.get("result"))
    return res


CELL_FILTER = re.compile(r"c(\d+)_id")


async def _survey_by_sex(conditions: dict, question: str, trace: dict) -> dict | None:
    """조사 문항 답에서 성별만 바꾸거나 남녀로 나눠 물음: 같은 표의 그 성별 응답 비율로 답한다."""
    spec = conditions.get("dynamic_spec")
    if not dynamic_indicator.survey_by_sex(spec):
        return None
    res = await run_in_threadpool(dynamic_indicator.parts_answer, conditions, spec, question)
    if res.get("status") != "ok":
        return None
    res.update(trace=trace, chart=charts.build(res["result"]))
    return res


def _prefetch(question: str) -> None:
    """검색 조건과 지표 분해를 질문 이해와 함께 준비한다."""
    from app.services.retrieval import slots as slot_parser

    if not prefetch.usable():
        return
    if get_settings().understand_merged != "gemma":
        slot_parser.begin(question)
    asked_mod.begin(question)


async def _new(
    question: str,
    state: dict | None,
    *,
    scoped_age_ratio: bool = False,
    said_alone: str = "",
    subject: str = "",
) -> tuple[dict, dict, str | None]:
    kept: dict[str, Any] = {}
    prev = state["conditions"] if state and state.get("conditions") else None

    if census := await turn_household._household_age_ratio(question):
        census.update(request_type=turn_request_kinds.NEW, question=question)
        return census, ask_conditions.sources_of(question, census["parsed"]), None

    def adjust(parsed: dict) -> dict:
        kept["original"] = parsed
        kept["sources"] = ask_conditions.sources_of(question, parsed)
        if prev:
            parsed, kept["sources"] = ask_session.inherit(
                parsed, kept["sources"], prev, state["sources"], question, said_alone, subject
            )
        if scoped_age_ratio:
            parsed.update(unsupported=True, cross=None, indicators=None, dynamic_spec=None)
            parsed["scoped_age_ratio"] = True
            if parsed.get("type") not in ("trend", "compare"):
                parsed["type"] = "value"
        return parsed

    if refused := await turn_search._off_domain(question):
        return refused, {}, None
    _prefetch(question)
    res = await qa.ask(question, adjust=adjust)
    stated = kept.get("original") or res.get("parsed") or {}
    if alt := await _composite(
        question, {**res, "parsed": stated}, state, resolved=res.get("parsed")
    ):
        res = alt
        if not (res.get("trace") or {}).get("plan_handoff"):
            kept["sources"] = ask_conditions.sources_of(question, stated)
    parsed = res.get("parsed") or {}
    sources = kept.get("sources") or ask_conditions.sources_of(question, parsed)
    notice = ask_conditions.inherited_notice(
        ask_conditions.effective(parsed, res.get("result") or {}), sources, prev
    )
    if parsed.get("housing_condition"):
        when = ask_conditions.period_text(parsed) if sources.get("period") == "inherited" else None
        regions = parsed.get("regions") or [] if sources.get("regions") == "inherited" else []
        res["search_question"] = " ".join(filter(None, (when, ", ".join(regions), question)))
    elif sources.get("indicator") == "inherited" and not scoped_age_ratio:
        res["search_question"] = turn_inheritance.inherited_question(parsed)
    if not (res.get("result") or {}).get("plan_reason") and res.get("status") in {
        "out_of_range",
        "region_not_in_year",
        "missing_data",
        "no_region_level",
    }:
        inherited = res.get("parsed") or {}
        for conditions, retry_sources, dropped in turn_inheritance.without_inherited(
            inherited, kept.get("original") or {}, sources
        ):
            again = await qa.answer(conditions, res.get("trace"), question)
            if again.get("status") != "ok":
                continue
            res, sources = again, retry_sources
            final = ask_conditions.effective(res["parsed"], res.get("result") or {})
            messages = [ask_conditions.inherited_notice(final, sources, prev)]
            if "period" in dropped:
                messages.append("앞 질문의 기간으로는 자료가 없어 기본 기간으로 답했습니다.")
            if "regions" in dropped:
                old = ", ".join(inherited.get("regions") or [])
                new = ", ".join(conditions.get("regions") or []) or "전국"
                messages.append(f"앞 질문의 지역({old})으로는 자료가 없어 {new}으로 답했습니다.")
            notice = " ".join(filter(None, messages))
            break
    res["chart"] = charts.build(res.get("result"))
    res["request_type"] = turn_request_kinds.NEW
    return res, sources, notice


def _ranked_by_other(question: str, scope, parsed: dict, trace: dict) -> bool:
    """복합 계산이 실패한 '상위 N개 시도의 …' 질문에서 사전 답을 버릴지 정한다.

    순위 기준과 물은 지표가 다를 때만 버린다. '인구 상위 3개 시도의 고령인구 비율'을 사전은 고령인구
    비율 상위 3곳으로 답해 다른 시도가 나온다. 질문 글자만 보고 단순 순위 질문까지 답변 불가로
    바꾸지 않는다.

    - 계획기가 여러 단계 계획을 세웠다가 실패하면 답변 불가로 한다.
    - 계획기가 단순하다고 하면 사전 답을 쓴다.
    - 계획을 세우지 못하면 '상위' 앞의 지표가 물은 지표와 다를 때 답변 불가로 한다.
    """
    from app.services.calculation import composite

    steps = ((trace or {}).get("composite") or {}).get("steps")
    if steps:
        return not composite.simple_plan(steps)
    before = question[: scope.start()]
    found = {indicators.canonical_name(n) or n for _, _, n in indicators.find_in_text(before)}
    asked = indicators.canonical_name(parsed.get("indicator") or "") or parsed.get("indicator")
    return bool(found - {asked})


async def _composite(
    question: str, res: dict, state: dict | None, *, resolved: dict | None = None
) -> dict | None:
    """복합 질문: Gemma 판별이 복합이라 하면 통계표를 찾아 계산 계획(steps)으로 답한다.

    계획이 단순하거나(연산 하나) 못 세우거나 값을 못 내면 None (사전 답이 그대로).
    """
    from app.services.calculation import composite

    parsed = res.get("parsed") or {}
    if res.get("clarification") or res.get("status") in table_guide.REFUSED:
        return None
    aggregate = composite.requested_aggregate(question)
    if (
        not aggregate
        and res.get("status") == "ok"
        and {"year_of", "extreme"} & set(parsed.get("asked") or {})
        and all(qa._year_text(r) for r in qa._leaves(res.get("result") or {}))
    ):
        return None
    trace = res.get("trace") or {}
    ranked_scope = composite.RANKED_SCOPE.search(question)
    filter_scope = composite.FILTER_SCOPE.search(question)
    if filter_scope and (trace.get("dict_meaning") or {}).get("same") is True:
        filter_scope = None
    fixed = (
        None
        if ranked_scope or aggregate
        else await asyncio.to_thread(composite.fixed_plan, question, parsed)
    )
    gated = ranked_scope or filter_scope or fixed or aggregate
    if not gated and not await composite.is_composite(question, trace):
        return None
    why = "값의 조건을 만족하는 지역을 물음" if filter_scope and not ranked_scope else ""
    why = why or str((trace.get("composite_gate") or {}).get("why") or "")
    flow.add("복합 판별", "복합", why[:120])
    sid = (state or {}).get("search_session") or table_guide.new_search_session()
    try:
        if fixed:
            found = composite.dictionary_handoff(parsed["indicator"])
        elif (
            aggregate
            and res.get("status") == "ok"
            and parsed.get("grounded")
            and not any(
                parsed.get(k)
                for k in ("indicators", "cross", "region_share", "dynamic_spec", "unsupported")
            )
        ):
            found = composite.dictionary_handoff(
                parsed["indicator"], res["result"].get("indicator")
            )
        else:
            found = await table_guide.find_tables(question, sid, None, None)
        effective = resolved or parsed
        if (
            get_settings().plan_binding == "on"
            and fixed is None
            and (res.get("status") != "ok" or not parsed.get("grounded"))
            and bound_answer.eligible(effective, found)
        ):
            alt = await bound_answer.answer(question, effective, found, trace)
        else:
            alt = await composite.answer(question, parsed, found, trace, fixed)
    except Exception as e:
        if composite.busy(e):
            raise
        ask_session.logger.exception("복합 질문 계산 실패")
        alt = None
    steps = (trace.get("composite") or {}).get("steps")
    if (
        alt is None
        and filter_scope
        and not aggregate
        and not ranked_scope
        and parsed.get("dictionary_shortcut")
        and steps
        and composite.simple_plan(steps)
    ):
        flow.add("복합 계산", "사전 답 유지", "계획이 단순 · 사전 답이 조건을 모두 담음")
        return None
    if alt is None and (aggregate or (filter_scope and not ranked_scope)):
        reason = (
            "요청하신 범위에서 중앙값을 계산하지 못했습니다."
            if aggregate == "median"
            else "요청하신 기간의 지역별 합계를 계산하지 못했습니다."
            if aggregate == "sum"
            else "질문의 조건을 만족하는 지역을 골라 계산하지 못했습니다."
        )
        flow.add("복합 계산", "답변 불가", reason)
        return {
            "status": "partial_match",
            "answer": reason,
            "parsed": parsed,
            "result": {"status": "partial_match", "final": True},
            "sources": [],
            "trace": trace,
        }
    if alt is None:
        if not ranked_scope or not _ranked_by_other(question, ranked_scope, parsed, trace):
            return None
        flow.add("복합 계산", "답변 불가", "요청한 순위에 해당하는 지역의 값을 확인하지 못함")
        return {
            "status": "partial_match",
            "answer": "요청하신 순위에 해당하는 지역을 골라 해당 통계를 계산하지 못했습니다.",
            "parsed": parsed,
            "result": {"status": "partial_match", "final": True},
            "sources": [],
            "trace": trace,
        }
    if dropped := _indicators_dropped_by(res, alt):
        trace["composite_kept_dictionary"] = {"dropped": sorted(dropped)}
        return None
    alt["search_session"] = sid
    alt["trace"] = trace
    return alt


def _answered_indicators(result: dict | None) -> set[str]:
    result = result or {}
    if result.get("split_by") == "indicator":
        return {p.get("indicator") for p in result.get("split") or [] if p.get("status") == "ok"}
    if result.get("status") == "ok" and result.get("indicator"):
        return {result["indicator"]}
    return set()


def _indicators_dropped_by(res: dict, alt: dict) -> set[str]:
    """사전 답이 지표마다 답한 것 중 복합 답에 없는 지표 (복합 답이 사전 답의 일부일 때만)."""
    if res.get("status") != "ok":
        return set()
    mine = _answered_indicators(res.get("result"))
    theirs = _answered_indicators(alt.get("result"))
    if len(mine) < 2 or not theirs or not theirs < mine:
        return set()
    return mine - theirs


async def _separate_measures(question, measures, state, user_id):
    if refused := await table_guide.off_domain_early(question):
        flow.add("범위 검사", refused.get("status"), "인구 통계에 없는 주제 (질문 이해 전에 거절)")
        refused.update(request_type=turn_request_kinds.NEW, question=question)
        return refused, {}, None

    async def answer_measure(name, asked):
        res, sources, _ = await ask_session._new(asked, state, subject=name)
        await ask_session._attach_tables(res, None, asked, user_id)
        return res, sources

    outcomes = await asyncio.gather(
        *(answer_measure(name, asked) for name, asked in measures), return_exceptions=True
    )
    answers = []
    primary = None
    measure_conditions = {}
    errors = []
    for (name, _), outcome in zip(measures, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            ask_session.logger.error("묶음 질문 계산 실패: %s", name, exc_info=outcome)
            errors.append(outcome)
            failure = {}
            if isinstance(outcome, HcxError) and outcome.is_rate_limit:
                wait = f" (약 {math.ceil(outcome.retry_after)}초 뒤)" if outcome.retry_after else ""
                failure = {
                    "status": "rate_limited",
                    "answer": "요청 한도에 도달했습니다. 잠시 후 다시 질문해 주세요." + wait,
                }
            answers.append((name, failure))
            continue
        res, sources = outcome
        answers.append((name, res))
        if res.get("status") == "ok" and res.get("result") and not res.get("clarification"):
            if primary is None:
                primary = res, sources
            measure_conditions[name] = ask_conditions.effective(
                res.get("parsed") or {}, res["result"]
            )

    if primary is None:
        first = next((out for out in outcomes if not isinstance(out, BaseException)), None)
        if first is None:
            raise errors[0]
        res, sources = first
        if not res.get("clarification"):
            res["answer"] = "\n\n".join(
                f"{name}\n{sub.get('answer') or '계산하지 못했습니다.'}" for name, sub in answers
            )
            res["question"] = question
        return res, sources, None

    res, sources = primary
    parsed = {**res["parsed"], "grounded": True}
    combined = multi_indicator.side_by_side(
        question, parsed, answers, res.get("trace") or {}, allow_partial=True
    )
    names = combined["parsed"].get("indicators") or []
    if len(kept := {n: measure_conditions[n] for n in names if n in measure_conditions}) > 1:
        combined["parsed"]["measure_conditions"] = kept
    combined.update(
        question=question,
        request_type=turn_request_kinds.NEW,
        chart=charts.build(combined["result"]),
    )
    return combined, sources, None


MOVE_INDICATOR = {"exclude": "전출자 수", "include": "이동자 수", "nation": "이동자 수"}


MOVE_TYPES = ("value", "trend", "compare", "rank")


async def _movement(question: str, scope: str, user_id: int | None, told: str | None = None):
    indicator = MOVE_INDICATOR[scope]

    def adjust(parsed: dict) -> dict:
        kind = parsed.get("type") if parsed.get("type") in MOVE_TYPES else "value"
        return {**parsed, "indicator": indicator, "type": kind}

    res = await qa.ask(question, adjust=adjust)
    if res.get("status") == "ok":
        res["chart"] = charts.build(res.get("result"))
        res.update(question=question, request_type=turn_request_kinds.REPLY)
        return res, ask_conditions.sources_of(question, res.get("parsed") or {}), told
    return await turn_search._movement_tables(
        question_clarify.merge_scope(question, scope), user_id, told
    )


READ_AS = "read_as"


def uses_question_lookup(res: dict) -> bool:
    """새 질문이나 재작성한 이어 묻기를 질문 전체로 조회한 결과인지 확인한다."""
    kind = res.get("request_type")
    return kind == turn_request_kinds.NEW or (
        kind == turn_request_kinds.CHANGE and bool(res.get(READ_AS))
    )


def talk_text(state: dict | None) -> str:
    """앞 대화를 질문 풀어 쓰기에 보일 글 (바로 앞 질문 · 조건 · 답).

    앞 답이 없으면 빈 글.
    """
    last = (state or {}).get("last") or {}
    if not state or not last.get("answer"):
        return ""
    recent = state.get("recent") or []
    lines = [f"질문: {last.get('question') or (recent[-1] if recent else '')}"]
    if (conditions := state.get("conditions") or {}).get("type"):
        rows = turn_summary.state_text(conditions, state.get("sources") or {})
        lines.append("조건: " + " · ".join(rows.splitlines()))
    lines.append(f"답: {turn_summary.last_text(last)}")
    return "\n".join(lines)


async def _as_read(
    reading: rephrase.Reading, state: dict | None, user_id: int | None
) -> tuple[dict, dict, str | None]:
    """풀어 쓴 질문으로 답한다.

    이어 묻는 말이면 말하지 않은 조건을 앞 대화에서 이어받는다.
    """
    asked = reading.question
    usable = bool(
        state
        and (state.get("last") or {}).get("status") == "ok"
        and (state.get("conditions") or {}).get("type") not in (None, *ask_conditions.NO_CONDITIONS)
    )
    before = state if reading.followup and usable else None
    if measures := await asyncio.to_thread(qa.separate_measures, asked):
        res, sources, notice = await _separate_measures(asked, measures, before, user_id)
    else:
        res, sources, notice = await ask_session._new(asked, before)
    res["request_type"] = turn_request_kinds.CHANGE if reading.followup else turn_request_kinds.NEW
    res["question"] = res[READ_AS] = asked
    return res, sources, notice
