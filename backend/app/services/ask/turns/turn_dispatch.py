from __future__ import annotations

import asyncio
import copy
import re

from app.core.config import get_settings
from app.services import qa
from app.services.ask import ask_followup, ask_session, chart_views, question_clarify
from app.services.ask import conditions as ask_conditions
from app.services.ask.answers import turn_answer
from app.services.ask.followups import (
    turn_clarification,
    turn_followup,
    turn_measure_changes,
    turn_region_changes,
    turn_restatement,
)
from app.services.ask.turns import turn_request_kinds, turn_responses, turn_summary
from app.services.language.josa import josa
from app.services.observability import flow, progress
from app.services.presentation import charts, display
from app.services.retrieval import table_guide
from app.services.review import refusal
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator


async def _turn(
    state: dict | None, question: str, selections: dict | None = None, user_id: int | None = None
) -> tuple[dict, dict, str | None]:
    progress.now(progress.UNDERSTAND)
    if refusal.instruction_request(question):
        flow.add("통계 질문 검사", "not_statistics", "내부 지시 요청")
        return (
            {
                "status": "not_statistics",
                "answer": refusal.INSTRUCTION_REFUSAL,
                "parsed": {},
                "result": {"status": "not_statistics"},
                "sources": [],
                "chart": None,
                "request_type": turn_request_kinds.UNCLEAR,
                "trace": {"instruction_request": True},
            },
            {},
            None,
        )
    pending = (state or {}).get("pending")
    if pending and pending.get("missing") == "question_clarification":
        original = pending["original_question"]
        kind = pending["clarification"]["kind"]
        choice = question
        clicked = bool(selections and selections.get("clarification_kind") == kind)
        if clicked:
            choice = selections.get("clarification_value") or question
        said = (
            None
            if clicked
            else await turn_clarification.restated_reply(
                original, pending["clarification"], question
            )
        )
        if said and said[0] == "reply":
            return await turn_clarification._clarified(said[1], None)
        if said is None:
            if kind == "local_region":
                regions = await asyncio.to_thread(indicators.find_regions, choice)
                has_indicator = bool(indicators.find_in_text(choice))
                region = question_clarify.region_reply(choice, regions, has_indicator)
                if region:
                    region = (
                        await asyncio.to_thread(
                            question_clarify.place_order, regions, turn_clarification._one_place
                        )
                        or region
                    )
                name = None if region or has_indicator else question_clarify.bare_region(choice)
                if name:
                    found = await asyncio.to_thread(indicators.resolve_region, name)
                    if found["status"] == "ok":
                        region = found["display"]
                    elif found[
                        "status"
                    ] == "ambiguous_region" and not turn_clarification._gave_up_asking(pending):
                        again = {
                            "kind": "local_region",
                            "prompt": josa(f"'{name}'", "은는")
                            + " 여러 곳에 있습니다. 어느 지역인가요?",
                            "options": list(found["candidates"]),
                        }
                        return turn_clarification._clarification_answer(original, again), {}, None
                if region:
                    merged = question_clarify.merge_region(original, region)
                    return await turn_clarification._clarified(merged, state)
            elif kind == "metro_count":
                if picked := question_clarify.metro_reply(choice):
                    return await turn_clarification._clarified(
                        question_clarify.merge_metros(original, picked), state
                    )
            elif kind == "table_cell":
                if code := dynamic_indicator.pick_option(choice, pending["clarification"]):
                    trace: dict = {}
                    context = pending["clarification"].get("context") or {}
                    res = await dynamic_indicator.answer_choice(original, context, code, trace)
                    if res is not None:
                        if not res.get("clarification"):
                            res["chart"] = charts.build(res.get("result"))
                        res.update(request_type=turn_request_kinds.REPLY, question=original)
                        return res, {}, None
            elif kind == "alternative":
                answers = (pending["clarification"].get("context") or {}).get("answers") or []
                code = dynamic_indicator.pick_option(choice, pending["clarification"])
                if code is None:
                    code = turn_region_changes.alternative_by_words(choice, answers)
                if code is not None:
                    if 0 <= int(code) < len(answers):
                        res = copy.deepcopy(answers[int(code)])
                        res["chart"] = charts.build(res.get("result"))
                        res.update(
                            request_type=turn_request_kinds.REPLY, question=original, trace={}
                        )
                        return res, {}, None
            elif scope := question_clarify.scope_reply(choice):
                return await turn_answer._movement(original, scope, user_id)
        if (said and said[0] == "new") or (
            said is None
            and (
                indicators.find_in_text(question)
                or re.search(r"몇|얼마|통계|알려|보여|안녕|취소", question)
            )
        ):
            state = None
            pending = None
        elif turn_clarification._gave_up_asking(pending):
            return await turn_clarification._after_asking(original, kind, user_id)
        else:
            return (
                turn_clarification._clarification_answer(original, pending["clarification"]),
                {},
                None,
            )

    if metros := question_clarify.metro_count(question):
        return turn_clarification._clarification_answer(question, metros), {}, None
    if scope := question_clarify.stated_scope(question):
        return await turn_answer._movement(question, scope, user_id)
    if (
        question_clarify.VAGUE_REGION.search(question)
        or question_clarify.MOVE_COUNT.search(question)
        or question_clarify.too_many_regions(question)
    ):
        regions = await asyncio.to_thread(indicators.find_regions, question)
        if clarification := question_clarify.detect(question, regions):
            if refused := await table_guide.off_domain_early(question):
                why = "인구 통계에 없는 주제 (되묻기 전에 거절)"
                flow.add("범위 검사", refused.get("status"), why)
                refused["request_type"], refused["question"] = turn_request_kinds.NEW, question
                return refused, {}, None
            return turn_clarification._clarification_answer(question, clarification), {}, None
    if (state or {}).get("search_session") and (
        selections
        or (
            (pending or {}).get("missing") == "table"
            and turn_clarification.is_choice_reply(question, pending.get("options") or [])
        )
    ):
        found = await table_guide.find_tables(
            question, state["search_session"], selections, user_id
        )
        if not table_guide.waiting_choice(found):
            pending = await turn_clarification._with_understanding(pending)
        if computed := await turn_clarification._after_table_choice(pending, found):
            return computed, turn_clarification._chosen_sources(pending, found), None
        res = table_guide.tables_answer(found)
        res["request_type"] = turn_request_kinds.REPLY
        if table_guide.waiting_choice(found) and (pending or {}).get("original_question"):
            res["question"], res["parsed"] = pending["original_question"], pending["parsed"]
        return res, {}, None
    if pending and pending.get("missing") == "year":
        said = await turn_clarification.restated_reply(
            pending["original_question"],
            {"kind": "year", "prompt": pending.get("prompt"), "options": []},
            question,
        )
        if said is None:
            merged = ask_followup.merge(pending["original_question"], question)
        else:
            merged = said[1] if said[0] == "reply" else None
        if merged:
            res, sources, notice = await ask_session._new(merged, None)
            res["request_type"], res["question"] = turn_request_kinds.REPLY, merged
            return res, sources, notice
    if pending and pending.get("missing") == "region":
        if picked := turn_region_changes.pick_region(question, pending.get("options") or []):
            conditions = ask_conditions.replace_region(
                state["conditions"], pending.get("region"), [picked]
            )
            res = await turn_answer._answer(conditions)
            res["request_type"] = turn_request_kinds.REPLY
            return res, {**state["sources"], "regions": "user"}, None
        options = pending.get("options") or []
        if len(options) > 1 and turn_region_changes.picks_all(question):
            conditions = ask_conditions.replace_region(
                state["conditions"], pending.get("region"), options
            )
            if qa.patterns.SUM_WORDS.search(question):
                conditions["aggregate"] = "sum"
            elif conditions.get("type") == "value" and conditions.get("aggregate") != "sum":
                conditions["type"] = "compare"
            flow.add("되묻기 답", "모두", ", ".join(options))
            res = await turn_answer._answer(conditions)
            res["request_type"] = turn_request_kinds.REPLY
            return res, {**state["sources"], "regions": "user"}, None

    if reply := turn_summary.chat_reply(question):
        return turn_responses._chat_answer(state, reply), {}, None
    if early := refusal.early_answer(question):
        flow.add("통계 질문 검사", early["status"], "통계 수치를 묻는 질문이 아님 (질문 이해 전)")
        if early["status"] == "chat":
            return turn_responses._chat_answer(state, early["answer"]), {}, None
        early["request_type"], early["question"] = turn_request_kinds.NEW, question
        return early, {}, None
    if state and (last := state.get("last")) and display.only_request(question):
        answer = display.format_answer(
            last.get("display_rows") or [],
            question,
            last.get("display_base") or last.get("answer") or "",
        )
        if answer:
            return (
                turn_responses._reuse(state, answer, last.get("chart"), ask_session.DETAIL),
                state["sources"],
                None,
            )
    usable = bool(
        state and (state.get("conditions") or {}).get("type") not in ask_conditions.NO_CONDITIONS
    )
    region_only = None
    if usable and (state.get("last") or {}).get("status") == ask_session.TABLES:
        region_only = await asyncio.to_thread(
            turn_region_changes.region_only_changes, question, state["conditions"]
        )
        region_only = region_only or turn_measure_changes.sex_only_changes(
            question, state["conditions"]
        )
        usable = region_only is not None
    has_talk_request = not turn_summary._talk_split_inner.get() and turn_summary.talk_summary_words(
        question
    )
    settings = get_settings()
    if (
        usable
        and turn_restatement.follow_enabled()
        and not has_talk_request
        and not (
            chart_views.chart_request(question)
            or turn_summary.summary_request(question)
            or turn_summary.detail_request(question)
            or turn_summary.source_request(question)
            or turn_summary.why_request(question)
            or turn_summary.table_question(question)
        )
    ):
        rule = (
            await turn_restatement._sure_rule(state, question)
            if settings.follow_sure_rules and not turn_restatement.unresolved_words(state)
            else None
        )
        if rule:
            flow.add("이어 묻기 판단", "규칙", f"{rule} 규칙이 잡음 → LLM 복원 건너뜀")
        elif (restated := await turn_restatement._restated(state, question)) is not None:
            return restated
    if measures := await asyncio.to_thread(qa.separate_measures, question):
        return await turn_answer._separate_measures(question, measures, state, user_id)
    if not usable and turn_summary.summary_request(question):
        if ((state or {}).get("last") or {}).get("answer"):
            last = state["last"]
            return (
                turn_responses._reuse(
                    state,
                    turn_summary.summary_text(last, question),
                    None,
                    turn_request_kinds.SUMMARY,
                ),
                {},
                None,
            )
        return turn_summary._nothing_to_summarize(), {}, None
    if (
        not usable
        and ((state or {}).get("last") or {}).get("answer")
        and (shape := chart_views.chart_request(question))
    ):
        last = state["last"]
        chart, text = chart_views.redraw(
            last.get("chart"), shape, last.get("status"), last.get("split_by")
        )
        return (
            turn_responses._reuse(state, text, chart, turn_request_kinds.CHART),
            state.get("sources") or {},
            None,
        )
    if (
        not usable
        and (pending or {}).get("missing") == "indicator"
        and (
            merged := await asyncio.to_thread(
                turn_clarification.with_asked_place, question, pending["place"]
            )
        )
    ):
        flow.add("지역 되묻기 답", "지역을 붙임", merged)
        res, sources, notice = await ask_session._new(merged, None)
        res["request_type"], res["question"] = turn_request_kinds.REPLY, merged
        return res, sources, notice
    if not usable and (only := await asyncio.to_thread(turn_region_changes.only_regions, question)):
        flow.add("지역만 말함", "되묻기", "이어 갈 조건이 없어 볼 통계를 묻는다")
        return turn_clarification._ask_indicator(*only), {}, None
    if not usable:
        return await turn_summary._new_as_read(question, state, user_id)

    return await turn_followup.continue_turn(
        state, question, selections, user_id, has_talk_request, region_only
    )
