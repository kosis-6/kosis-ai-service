"""변경된 통계 조건을 적용하고 필요하면 검색 후보를 다시 조회한다."""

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
                # 함께 다시 계산하면 그 표 지표만 빠진 답이 된다: 처음부터 지표마다 나눠 묻는다
                res = await turn_measure_requests._measures_apart(question, asks, state, user_id)
            else:
                if res is None:
                    gated = turn_subject._dict_swap(delta.get("changes") or {}, conditions)
                    if gated:
                        # 앞 지표(표 경로)의 게이트 사유 · 근거 없음 · 표 계산 명세를 물려받으면
                        # 게이트가 돌지 않거나 앞 사유로 넘긴다: 바뀐 사전 지표로 새로 본다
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
                        # 변경 추출이 사전 지표로 바꿔 넣었는데 사용자의 말에 그 지표가
                        # 담지 못한 조건이 있다 ('전체 이혼 수 중 외국인 아내와 이혼한 수의
                        # 비율' → '혼인 대비 이혼 건수 비율'). 새 질문과 같은 게이트로 걸러
                        # 말 그대로 새 질문 경로로 보낸다 (11/30 D안)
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
            res[turn_subject.CHART_READ] = delta.get(
                "chart"
            )  # 말한 모양은 handle 이 마지막에 붙인다
            return res, sources, None
        delta["request_type"] = turn_request_kinds.NEW
    return None
