from __future__ import annotations

import asyncio

from app.services import qa
from app.services.ask import ask_session
from app.services.ask import conditions as ask_conditions
from app.services.ask.answers import turn_answer, turn_household
from app.services.ask.followups import turn_inheritance, turn_measure_requests, turn_subject
from app.services.ask.turns import turn_request_kinds
from app.services.observability import flow
from app.services.retrieval import table_guide


async def answer_change(question, state, user_id, delta, recent, trace):
    if delta["request_type"] == turn_request_kinds.SUMMARY and delta["changes"]:
        delta["request_type"] = turn_request_kinds.CHANGE
    if delta["request_type"] == turn_request_kinds.CHANGE:
        delta["changes"] = await asyncio.to_thread(
            turn_inheritance.unit_scope_changes, delta["changes"], state["conditions"], question
        )
        conditions, changed = ask_conditions.apply_changes(state["conditions"], delta["changes"])
        if changed and qa.parsing.stage_asked(question):
            conditions["asked"] = {**(conditions.get("asked") or {}), "stage": True}
        if recent:
            conditions, changed = ask_conditions.with_recent(conditions, changed, recent)
        if changed:
            res = None
            sources = {
                **state["sources"],
                **{k: "user" for k in changed if k in ask_conditions.LABELS},
            }
            asks = turn_measure_requests.measure_questions(conditions)
            if (
                "regions" in changed
                and (state.get("last") or {}).get("status") == ask_session.TABLES
            ):
                res = await turn_household._household_age_ratio(
                    turn_inheritance.inherited_question(conditions)
                )
            if res is None and asks and turn_measure_requests.lost_measures(conditions):
                res = await turn_measure_requests._measures_apart(question, asks, state, user_id)
            else:
                if res is None:
                    gated = turn_subject._dict_swap(delta.get("changes") or {}, conditions)
                    if gated:
                        conditions = {
                            k: v for k, v in conditions.items() if k not in ask_session.PREV_ROUTE
                        }
                    if changed == {"sex"}:
                        res = await turn_answer._survey_by_sex(
                            conditions, question, trace
                        ) or await turn_household._other_sex_table(conditions, trace)
                    res = res or await turn_answer._answer(
                        conditions, trace, question if gated else ""
                    )
                    if gated and (res.get("parsed") or {}).get("gate_reasons"):
                        why = " · ".join(res["parsed"]["gate_reasons"])
                        flow.add(
                            "이어 묻기 지표",
                            "사전 지표 버림",
                            f"{conditions['indicator']}: {why}"[:200],
                        )
                        return await ask_session._new(question, state)
                status = res.get("status")
                retry_region = (
                    status in ask_session.REGION_RETRY_STATUSES
                    and "regions" in changed
                    and conditions.get("dynamic_spec")
                )
                retry_period = "period" in changed and status == "out_of_range"
                if (status in table_guide.SEARCH_INSTEAD or retry_period) and asks:
                    res = await turn_measure_requests._measures_apart(
                        question, asks, state, user_id
                    )
                elif status in table_guide.SEARCH_INSTEAD or retry_region or retry_period:
                    res["search_question"] = turn_inheritance.inherited_question(conditions)
            res["request_type"] = turn_request_kinds.CHANGE
            res[turn_subject.CHART_READ] = delta.get("chart")
            return res, sources, None
        delta["request_type"] = turn_request_kinds.NEW
    return None
