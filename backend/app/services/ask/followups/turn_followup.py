from __future__ import annotations

import asyncio

from app.services import qa
from app.services.ask import ask_session, chart_views, periods, rephrase
from app.services.ask.answers import turn_answer, turn_household, turn_search
from app.services.ask.followups import (
    turn_change_answer,
    turn_inheritance,
    turn_measure_changes,
    turn_measure_requests,
    turn_region_changes,
    turn_subject,
)
from app.services.ask.turns import turn_request_kinds, turn_responses, turn_summary
from app.services.language import timeref
from app.services.observability import flow
from app.services.presentation import answer_summary
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator


async def continue_turn(state, question, selections, user_id, has_talk_request, region_only):
    if not has_talk_request and await asyncio.to_thread(
        turn_subject.wants_other_statistics, question
    ):
        flow.add("후속 질문", "새 질문으로", "볼 통계를 스스로 말함 → 앞 조건을 이어받지 않음")
        return await ask_session._new(question, None)
    if (
        turn_household.HOUSEHOLD_AGE_RATIO.fullmatch(question)
        or qa.housing_population_condition(question)
        or qa.birth_sex_ratio_reference(question)
        or qa.BIRTH_SEX_RATIO_WORDS.search(question)
        or (
            not has_talk_request
            and await asyncio.to_thread(turn_subject.complete_question, question)
        )
        or (
            not has_talk_request
            and await asyncio.to_thread(turn_subject.region_list_question, question)
        )
    ):
        return await ask_session._new(question, state)

    if (state.get("last") or {}).get("status") == "ok" and (
        aged := turn_measure_changes.age_only_change(question, state["conditions"])
    ):
        res = await turn_answer._answer(aged)
        res["request_type"] = turn_request_kinds.CHANGE
        return res, state["sources"], None

    if (state.get("last") or {}).get("status") == "ok":
        apart = turn_region_changes.members_apart(question, state["conditions"])
        if regrouped := apart or turn_region_changes.members_together(
            question, state["conditions"]
        ):
            did = "묶음 풀기" if apart else "한 덩어리로"
            flow.add("후속 질문", did, ", ".join(regrouped["regions"]))
            res = await turn_answer._answer(regrouped)
            res["request_type"] = turn_request_kinds.CHANGE
            return res, state["sources"], None

    if switched := await asyncio.to_thread(
        turn_inheritance.survey_switch, question, state["conditions"]
    ):
        res = await turn_answer._answer(switched)
        res["request_type"] = turn_request_kinds.CHANGE
        return res, state["sources"], None

    has_last = bool((state.get("last") or {}).get("answer"))
    view = chart_views.chart_request(question) if has_last else None
    delta = None
    by_sex = (
        await asyncio.to_thread(turn_measure_changes.sex_view_changes, question, state)
        if has_last
        else None
    )
    if by_sex:
        view = None
    elif has_last and (
        asked := await asyncio.to_thread(turn_measure_changes.sex_split_question, question, state)
    ):
        flow.add("후속 질문", "새 질문으로", asked)
        res, sources, notice = await ask_session._new(asked, state)
        res["question"] = asked
        return res, sources, notice
    if has_last and view is None and has_talk_request:
        split_trace: dict = {}
        reqs = await ask_session.split_talk(question, split_trace)
        flow.add(
            "후속 질문",
            "정리 말 나누기",
            str((split_trace.get("talk_split") or {}).get("requests")),
        )
        asks = [r["text"] for r in reqs or [] if r["kind"] == "question"]
        wants = reqs is not None and any(r["kind"] == "summary" for r in reqs)
        whole = await asyncio.to_thread(
            turn_summary.whole_talk_summary_request, question, state.get("answered")
        )
        if reqs is None or not asks:
            wants, asks = whole, []
        if wants and not asks:
            res, sources, notice = await ask_session._talk_summary(state, question)
            res.setdefault("trace", {}).update(split_trace)
            return res, sources, notice
        if wants and asks:
            return await turn_summary._talk_and_ask(
                state, question, reqs, selections, user_id, split_trace
            )
    if has_last and view is None and await asyncio.to_thread(turn_summary.detail_request, question):
        last = state["last"]
        return (
            turn_responses._reuse(state, last["answer"], last.get("chart"), ask_session.DETAIL),
            state["sources"],
            None,
        )
    if has_last and view is None and await asyncio.to_thread(turn_summary.source_request, question):
        if text := turn_summary.source_text(state["last"]):
            return (
                turn_responses._reuse(state, text, None, ask_session.SOURCE),
                state["sources"],
                None,
            )
    if view is None and await asyncio.to_thread(turn_summary.table_question, question):
        return await turn_search._find_tables(question, state, user_id)
    asked_why = (
        has_last and view is None and await asyncio.to_thread(turn_summary.why_request, question)
    )
    if asked_why and state["last"].get("summary"):
        text = f"{turn_summary.NO_CAUSE}\n{answer_summary.text(state['last']['summary'])}"
        return (
            turn_responses._reuse(
                state, text, state["last"].get("chart"), turn_request_kinds.SUMMARY
            ),
            state["sources"],
            None,
        )
    read_followup = view is None and not (has_last and turn_summary.summary_request(question))
    if view is None and (
        asked := await asyncio.to_thread(turn_measure_changes.ratio_followup, question, state)
    ):
        flow.add("비율 후속 질문", "새 질문으로", asked)
        res, sources, notice = await ask_session._new(
            asked, state, scoped_age_ratio=bool(state["conditions"].get("ages"))
        )
        res["request_type"], res["question"] = turn_request_kinds.CHANGE, asked
        return res, sources, notice
    if read_followup:
        trace: dict = {}
        reverse_birth_ratio = qa.BIRTH_RATIO_OPPOSITE.get(state["conditions"].get("indicator"))
        if reverse_birth_ratio and turn_measure_changes.BIRTH_RATIO_REVERSE_REPLY.fullmatch(
            question
        ):
            delta = turn_measure_requests._change({"indicator": reverse_birth_ratio, "sex": "계"})
        elif reverse_birth_ratio and (
            reply := turn_measure_changes.BIRTH_RATIO_COUNT_REPLY.fullmatch(question)
        ):
            delta = turn_measure_requests._change(
                {"birth_ratio_base": qa.birth_ratio_count(reply["count"])}
            )
        elif by_sex:
            delta = turn_measure_requests._change(by_sex)
            flow.add("후속 질문", "남녀로 나눔", str(by_sex))
        elif year_reply := periods.YEAR_ONLY_REPLY.fullmatch(question):
            delta = turn_measure_requests._change({"year": int(year_reply[1])})
            flow.add("후속 질문", "연도 변경", f"{year_reply[1]}년")
        elif latest := turn_measure_changes.latest_changes(question, state["conditions"]):
            delta = turn_measure_requests._change(latest)
            flow.add("후속 질문", "최신 자료로", "자료 마지막 해")
        elif before := periods.years_before_changes(question, state["conditions"]):
            delta = turn_measure_requests._change(before)
            flow.add("후속 질문", "N년 전과 비교", f"{before['start_year']}년부터")
        elif versus := await asyncio.to_thread(
            turn_region_changes.versus_changes, question, state["conditions"]
        ):
            delta = turn_measure_requests._change(versus)
            flow.add("후속 질문", "비교 지역 더함", ", ".join(versus["regions"]["value"]))
        elif months := periods.month_reply(question):
            delta = turn_measure_requests._change(months)
            flow.add("후속 질문", "달 변경", str(months))
        elif turn_measure_changes.period_length_reply(
            question
        ) or turn_measure_changes.recent_trend_reply(question, state["conditions"]):
            delta = turn_measure_requests._change({})
            flow.add("후속 질문", "기간 길이 변경", f"{periods.recent_years(question)}년")
        elif order := turn_measure_changes.order_changes(question, state["conditions"]):
            delta = turn_measure_requests._change(order)
            flow.add("후속 질문", "순위 순서 변경", "낮은 순" if order["ascending"] else "높은 순")
        elif scope := await asyncio.to_thread(
            turn_measure_changes.rank_scope_changes, question, state["conditions"]
        ):
            delta = turn_measure_requests._change(scope)
            flow.add("후속 질문", "목록 범위", scope.get("within") or scope.get("sido"))
        elif ages := await asyncio.to_thread(
            turn_measure_changes.age_only_changes, question, state["conditions"]
        ):
            delta = turn_measure_requests._change(ages)
            label = ", ".join(indicators.age_label(band) for band in ages["ages"])
            flow.add("후속 질문", "연령 변경", label)
        elif turn_region_changes.composition_request(question):
            delta = turn_measure_requests._change({"type": "composition"})
        elif split := await asyncio.to_thread(
            turn_region_changes.region_split_changes, question, state["conditions"]
        ):
            delta = turn_measure_requests._change(split)
        elif region_only := region_only or await asyncio.to_thread(
            turn_region_changes.region_only_changes, question, state["conditions"]
        ):
            delta = turn_measure_requests._change(region_only)
        else:
            asked = (
                chart_views.condition_part(question)
                if chart_views.chart_shape(question)
                else question
            )
            delta = await ask_session.extract(state, asked, trace)
            if delta["request_type"] == ask_session.STANDALONE:
                flow.add("후속 질문", turn_request_kinds.NEW, "독립 질문으로 해석")
                res, sources, notice = await ask_session._new(question, None)
                res.setdefault("trace", {}).update(trace)
                return res, sources, notice
            if delta["request_type"] == turn_request_kinds.REPORT and await asyncio.to_thread(
                turn_inheritance.asks_new_numbers, question, state.get("answered")
            ):
                flow.add("후속 질문", "report 아님", "지표 · 연도를 말함 → 새 통계를 묻는 말")
                delta["request_type"] = turn_request_kinds.NEW
            if delta["request_type"] == turn_request_kinds.REPORT and has_last:
                flow.add("후속 질문", turn_request_kinds.REPORT, "지금까지의 답을 묶어 달라는 말")
                return await ask_session._talk_summary(state, question)
            if (
                delta["request_type"] == turn_request_kinds.CHANGE
                and "indicator" not in delta["changes"]
                and await asyncio.to_thread(
                    turn_measure_changes.asks_other_people, question, state["conditions"]
                )
            ):
                delta["request_type"] = turn_request_kinds.NEW
            now = state["conditions"].get("indicator") or ""
            if (
                delta["request_type"] == turn_request_kinds.CHANGE
                and delta["changes"].get("indicator") in (None, now)
                and dynamic_indicator.one_of_joined(question, now)
            ):
                flow.add("후속 질문", turn_request_kinds.NEW, "앞 지표가 합친 둘 중 하나만 물음")
                delta["request_type"] = turn_request_kinds.NEW
            if delta["unclear"] and await asyncio.to_thread(
                turn_subject.names_other_statistics, question, state["conditions"]
            ):
                flow.add("후속 질문", turn_request_kinds.NEW, "앞 답에 없는 통계를 스스로 말함")
                delta.update(request_type=turn_request_kinds.NEW, unclear=None)
            if delta[
                "request_type"
            ] == turn_request_kinds.CHANGE and turn_measure_changes.asks_new_view(
                question, delta["changes"]
            ):
                flow.add(
                    "후속 질문", turn_request_kinds.NEW, "지표와 보는 방식을 함께 말함 → 새 질문"
                )
                delta["request_type"] = turn_request_kinds.NEW
            if (
                delta["request_type"] == turn_request_kinds.CHANGE
                and (delta.get("changes") or {}).get("sex") in ("남", "여")
                and turn_measure_changes.says_both_sexes(question)
            ):
                rest = {k: v for k, v in delta["changes"].items() if k != "sex"}
                delta["changes"] = {**rest, "split_sex": True}
            changes = delta.get("changes") or {}
            if (
                delta["request_type"] == turn_request_kinds.CHANGE
                and (changes.get("type") or state["conditions"].get("type")) == "rank"
                and (low := qa.said_order(question)) is not None
                and changes.get("ascending") is not low
            ):
                delta["changes"] = {**changes, "ascending": low}
                flow.add("후속 질문", "순위 순서", "낮은 순" if low else "높은 순")
            if delta["request_type"] == turn_request_kinds.CHANGE:
                changes = delta.get("changes") or {}
                if (split := turn_measure_changes.sex_split_changes(question, changes)) is not None:
                    delta["changes"] = changes = split
                    flow.add("후속 질문", "남녀 나눠 보기", "남 · 여를 따로")
                if (
                    added := await asyncio.to_thread(
                        turn_region_changes.compare_region_changes,
                        question,
                        state["conditions"],
                        changes,
                    )
                ) is not None:
                    delta["changes"] = changes = added
                    flow.add("후속 질문", "비교 지역 더함", ", ".join(added["regions"]["value"]))
                if (
                    aged := turn_measure_changes.age_indicator_changes(question, changes)
                ) is not None:
                    delta["changes"] = changes = aged
                    label = ", ".join(indicators.age_label(band) for band in aged["ages"])
                    flow.add("후속 질문", "연령 지표를 인구 + 연령으로", label)
                if (
                    pointed := turn_region_changes.pointed_region_changes(question, state, changes)
                ) is not None:
                    delta["changes"] = changes = pointed
                    flow.add(
                        "후속 질문", "앞 답의 1위 지역", ", ".join(pointed["regions"]["value"])
                    )
                if (
                    period := turn_region_changes.out_of_range_period(changes, state)
                ) is not changes:
                    delta["changes"] = period
                    flow.add("후속 질문", "범위 밖 뒤 기간", f"{period['year']}년 한 해")
        recent = None
        read_months = delta["request_type"] == turn_request_kinds.CHANGE
        if delta["request_type"] != turn_request_kinds.NEW and (
            rephrase.THAT_TIME.search(question) or not turn_subject.names_indicator(question, {})
        ):
            anchor = next((r for r in timeref.find(question) if r["kind"] == "span_until"), None)
            recent = periods.recent_years(question) if not anchor else None
            year = (
                periods.follow_year(question, state["conditions"])
                if not (anchor or recent)
                else None
            )
            if anchor or recent or year:
                changes = {
                    k: v
                    for k, v in (delta.get("changes") or {}).items()
                    if k not in ("year", "start_year", "end_year")
                }
                if anchor:
                    period = timeref.period(anchor, ask_session.date.today())
                    changes.update(start_year=period["start"], end_year=period["end"])
                    if changes.get("type") in ("value", "compare"):
                        changes["type"] = "trend"
                elif year:
                    changes["year"] = year
                delta.update(request_type=turn_request_kinds.CHANGE, unclear=None, changes=changes)
            read_months = not (anchor or recent)
        if read_months and (months := qa.months_asked(question)):
            delta["changes"] = {**(delta.get("changes") or {}), "months_each": months}
        if delta["unclear"]:
            return turn_responses._unclear(state, delta["unclear"]), state["sources"], None
        if changed_answer := await turn_change_answer.answer_change(
            question, state, user_id, delta, recent, trace
        ):
            return changed_answer
        if delta["request_type"] == turn_request_kinds.CHART:
            view = delta["chart"]

    if has_last and (view or (delta and delta["request_type"] == turn_request_kinds.CHART)):
        last = state["last"]
        chart, text = chart_views.redraw(
            last.get("chart"), view or "chart", last.get("status"), last.get("split_by")
        )
        return (
            turn_responses._reuse(state, text, chart, turn_request_kinds.CHART),
            state["sources"],
            None,
        )
    if has_last and (delta is None or delta["request_type"] == turn_request_kinds.SUMMARY):
        last = state["last"]
        return (
            turn_responses._reuse(
                state,
                turn_summary.summary_text(last, question),
                last.get("chart"),
                turn_request_kinds.SUMMARY,
            ),
            state["sources"],
            None,
        )

    if asked := turn_subject.other_subject_question(question, state["conditions"]):
        flow.add("다른 지표 후속 질문", "직전 지역 · 기간을 붙임", asked)
        res, sources, notice = await ask_session._new(asked, state, said_alone=question)
        return res, sources, notice
    return await ask_session._new(question, state)
