from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from datetime import date as date
from importlib import import_module
from uuid import uuid4

from app.agent import report_offer, report_router
from app.core.config import get_settings as get_settings
from app.services import qa as qa
from app.services.ask import ask_session, asked_gap, chart_views
from app.services.ask import conditions as ask_conditions
from app.services.ask import conversations as conversations
from app.services.ask import rephrase as rephrase
from app.services.ask.answers import turn_answer, turn_answer_merge
from app.services.ask.followups import turn_subject
from app.services.ask.turns import turn_request_kinds, turn_state
from app.services.language import timeref as timeref
from app.services.llm import llm_calls, prefetch
from app.services.llm import search_llm as search_llm
from app.services.llm.hcx_client import RATE_LIMIT_CODE, HcxError
from app.services.memory_cache import MemoryCache
from app.services.observability import flow, progress
from app.services.presentation import charts as charts
from app.services.presentation import display, llm_wording
from app.services.qa import understand_merged
from app.services.reporting import reports as reports
from app.services.retrieval import search as search
from app.services.retrieval import table_guide
from app.services.review import refusal as refusal
from app.services.statistics import indicators as indicators
from app.services.table_binding import dynamic_indicator

logger = logging.getLogger(__name__)


SESSION_FOR = timedelta(hours=1)


TURNS_FOR = timedelta(days=30)


STATE_CACHE = MemoryCache("chat_state", maxsize=2048, ttl=3600)


RECENT = 10


REPLY_MAX_CHARS = 25


FOLLOW_MAX_TOKENS = 512


DETAIL = "detail"


SOURCE = "source"


CHAT = "chat"


TABLES = "tables"


STANDALONE = "standalone"


ASK_INDICATOR = "asked_place"


REGION_RETRY_STATUSES = ("missing_data", "no_region_level")


CHART_VIEWS = charts.VIEWS


SUMMARY_REQUEST = re.compile(
    r"^\s*((한|두|세)\s*줄로|짧게|간단히|간단하게|간략히)?\s*(요약|정리)\s*"
    r"(좀\s*)?(해\s*(줘요?|주세요|줄래요?|봐요?|주라)?|부탁\s*(해요?|합니다|드려요)?)?\s*[.!?~]*$"
)


_locks: dict[str, asyncio.Lock] = {}


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return f"A_{uuid4().hex[:12]}"


def same_owner(state: dict, user_id: int | None) -> bool:
    if "user_id" not in state:
        return False
    owner = state["user_id"]
    return owner is None or owner == user_id


def _lock(session_id: str) -> asyncio.Lock:
    if len(_locks) > 1000:
        for key in [k for k, lock in _locks.items() if not lock.locked()]:
            _locks.pop(key, None)
    return _locks.setdefault(session_id, asyncio.Lock())


PREV_ROUTE = ("grounded", "ungrounded_by", "gate_reasons", "other_cell", "dynamic_spec")


SHAPED_KINDS = (turn_request_kinds.NEW, turn_request_kinds.CHANGE)


UNCOMPUTED = ("tables", "partial_match", "no_joint_table")


AFTER_ANSWER_STAGES = ("answer_wording", "refusal_reason", "report_agent", "report_write")


async def handle(
    session_id: str | None,
    question: str,
    user_id: int | None = None,
    selections: dict | None = None,
    listed: bool = True,
    chart_view: str | None = None,
) -> dict:
    """질문 한 턴을 처리하고 답과 대화 상태를 저장한다.

    Args:
        session_id: 대화 세션 ID. 없으면 새로 만든다.
        question: 사용자 질문.
        user_id: 로그인한 사용자 ID.
        selections: 되묻기에서 고른 값.
        listed: False면 지난 대화 목록에 남기지 않는다.
        chart_view: 로그인하지 않은 화면이 보낸 마지막 차트 모양. 로그인하면 저장한 모양을 읽는다.

    Returns:
        화면에 보낼 응답.
    """
    sid = session_id or new_id()
    said, question = question, indicators.spell_out_regions(question)
    steps = flow.start()
    calls = llm_calls.start()
    understand_merged.start()
    async with prefetch.request(), _lock(sid):
        state, expired = await turn_state._load(sid)
        moved = state is not None and not same_owner(state, user_id)
        if state is None and session_id:
            sid = new_id()
        if moved:
            sid, state, expired = new_id(), None, False
        if user_id is not None and state is not None:
            await turn_state._restore_chart_view(sid, state, user_id)
        elif state is not None:
            turn_state._show_chart_as(state, chart_view)
        if listed and report_router.wants(question, state):
            standalone_stat = bool(
                report_router.STAT_REQUEST.search(question)
                and await asyncio.to_thread(indicators.find_in_text, question)
            )
            if report_router.wants(question, state, standalone_stat=standalone_stat):
                return await ask_session._agent_turn(
                    sid, state, question, user_id, steps, calls, expired, moved
                )
            if state and (agent := report_router.agent_state(state)).get("pending"):
                state = {**state, "report_agent": {**agent, "pending": None, "candidates": []}}
        res, sources, notice = await ask_session._turn(state, question, selections, user_id)
        talk = res.get("talk_summary")
        asked = talk["asked"] if talk else question
        read_as = res.get(turn_answer.READ_AS)
        meant = read_as or asked
        read = res.pop(turn_subject.CHART_READ, None)
        await ask_session._attach_tables(res, state, meant, user_id)
        await refusal.finalize(res, meant)
        if res.get("status") == "no_joint_table" and (
            each := await turn_answer_merge._each_instead(res, meant)
        ):
            res, sources = each, each.get("sources") or {}
        qa.finish_understand_cache(res, None)
        await dynamic_indicator.finish_plan_cache(res, None)
        res.pop(turn_answer.READ_AS, None)
        await llm_wording.rewrite(res, meant)
        if res.get("status") in UNCOMPUTED:
            computing = [c for c in calls if c.get("stage") not in AFTER_ANSWER_STAGES]
            if limited := llm_calls.last_rate_limit(computing):
                raise HcxError(
                    RATE_LIMIT_CODE,
                    "호출 제한으로 답을 내지 못함",
                    429,
                    retry_after=limited.get("retry_after"),
                )
        if res.get("request_type") in SHAPED_KINDS:
            told = chart_views.with_asked_shape(res, asked, read)
            notice = " ".join(filter(None, [notice, told])) or None
        display.apply(res, asked)
        progress.now(progress.WRAP_UP)
        if "summary" not in res:
            res["summary"] = turn_answer_merge._summary(res.get("result"))
        turn_answer_merge._attach_figure(res)
        if ask_conditions.sex_not_split(res.get("parsed") or {}, res.get("result") or {}):
            word = "남자" if res["parsed"]["sex"] == "남" else "여자"
            told = f"이 지표는 성별로 나뉜 자료가 없어 {word}만 보지 못하고 전체 값으로 답했습니다."
            notice = " ".join(filter(None, [notice, told]))
        if gap := await asyncio.to_thread(asked_gap.gaps, res, asked, sources or {}, notice):
            res.setdefault("trace", {})["asked_gap"] = gap
            notice = " ".join(filter(None, [notice, *gap]))
        if not res.get("chart") and (reason := charts.omission_reason(res.get("result"))):
            notice = " ".join(filter(None, [notice, reason]))
        if expired:
            notice = " ".join(filter(None, ["시간이 지나 이전 조건이 초기화됐습니다.", notice]))
        if moved:
            notice = " ".join(
                filter(None, ["로그인 상태가 바뀌어 새 대화로 시작했습니다.", notice])
            )
        after = turn_state.next_state(state, question, res, sources)
        res.pop("display_base", None)
        after["user_id"] = user_id
        if listed:
            report_offer.update(state, res, after, user_id)
        if talk:
            parts = [talk["answer"], res.get("answer") or ""]
            if talk["first"] == "question":
                parts.reverse()
            res["answer"] = "\n\n".join(p for p in parts if p).strip()
            res["talk_summary"] = talk
        res.setdefault("question", question)
        res["session_id"] = sid
        res["applied"] = (
            []
            if res.get("status") in (TABLES, *table_guide.REFUSED)
            else ask_conditions.applied(
                after.get("conditions") or {},
                after.get("sources") or {},
                include_regions=(res.get("result") or {}).get("status")
                not in {
                    "unknown_region",
                    "ambiguous_region",
                    "missing_region",
                    "region_not_in_year",
                },
            )
        )
        res["notice"] = notice
        first_line = (res.get("answer") or "").strip().split("\n")[0][:80]
        flow.add("최종 답", res.get("status"), f"{res.get('request_type') or ''} · {first_line}")
        res.setdefault("trace", {})["flow"] = list(steps)
        res["trace"]["llm_calls"] = list(calls)
        await turn_state._save(sid, after, res, state, said, user_id, listed)
    return res


_MOVED = {
    "BIRTH_RATIO_COUNT_REPLY": "app.services.ask.followups.turn_measure_changes",
    "CHANGE": "app.services.ask.turns.turn_request_kinds",
    "CHART": "app.services.ask.turns.turn_request_kinds",
    "CHART_READ": "app.services.ask.followups.turn_subject",
    "NEW": "app.services.ask.turns.turn_request_kinds",
    "NO_CAUSE": "app.services.ask.turns.turn_summary",
    "REPLY": "app.services.ask.turns.turn_request_kinds",
    "REPORT": "app.services.ask.turns.turn_request_kinds",
    "RESTATE_FAILED": "app.services.ask.followups.turn_restatement",
    "RESTATE_UNCLEAR": "app.services.ask.followups.turn_restatement",
    "SUMMARY": "app.services.ask.turns.turn_request_kinds",
    "UNCLEAR": "app.services.ask.turns.turn_request_kinds",
    "_after_table_choice": "app.services.ask.followups.turn_clarification",
    "_agent_turn": "app.services.ask.turns.turn_responses",
    "_also_answer": "app.services.ask.answers.turn_answer_merge",
    "_asks_town": "app.services.ask.answers.turn_search",
    "_attach_cards": "app.services.ask.answers.turn_answer_merge",
    "_attach_figure": "app.services.ask.answers.turn_answer_merge",
    "_attach_tables": "app.services.ask.answers.turn_search",
    "_axis_rank": "app.services.ask.answers.turn_answer_merge",
    "_change": "app.services.ask.followups.turn_measure_requests",
    "_chat": "app.services.ask.turns.turn_summary",
    "_chosen_sources": "app.services.ask.followups.turn_clarification",
    "_composite": "app.services.ask.answers.turn_answer",
    "_cross_dynamic": "app.services.ask.answers.turn_table_values",
    "_dictionary_kept_without_value": "app.services.ask.answers.turn_table_values",
    "_dynamic_instead": "app.services.ask.answers.turn_table_values",
    "_each_instead": "app.services.ask.answers.turn_answer_merge",
    "_exact_over_alternative": "app.services.ask.answers.turn_table_values",
    "_fill_asked": "app.services.ask.answers.turn_answer_merge",
    "_follow_chat": "app.services.ask.turns.turn_summary",
    "_indicators_dropped_by": "app.services.ask.answers.turn_answer",
    "_key": "app.services.ask.turns.turn_state",
    "_leftover_words": "app.services.ask.answers.turn_table_values",
    "_new": "app.services.ask.answers.turn_answer",
    "_other_dictionary_indicator": "app.services.ask.answers.turn_search",
    "_other_sex_table": "app.services.ask.answers.turn_household",
    "_prefetch": "app.services.ask.answers.turn_answer",
    "_ranked_by_other": "app.services.ask.answers.turn_answer",
    "_replace_answer": "app.services.ask.answers.turn_answer_merge",
    "_reuse": "app.services.ask.turns.turn_responses",
    "_same_dictionary_table": "app.services.ask.answers.turn_answer_merge",
    "_same_table_side": "app.services.ask.answers.turn_table_values",
    "_save": "app.services.ask.turns.turn_state",
    "_search_after": "app.services.ask.answers.turn_search",
    "_side_question": "app.services.ask.answers.turn_table_values",
    "_sure_rule": "app.services.ask.followups.turn_restatement",
    "_survey_by_sex": "app.services.ask.answers.turn_answer",
    "_table_for_asked_year": "app.services.ask.answers.turn_search",
    "_tables_first": "app.services.ask.answers.turn_search",
    "_talk_split_inner": "app.services.ask.turns.turn_summary",
    "_talk_summary": "app.services.ask.turns.turn_summary",
    "_turn": "app.services.ask.turns.turn_dispatch",
    "_with_chosen_period": "app.services.ask.followups.turn_clarification",
    "_with_demographics": "app.services.ask.followups.turn_measure_changes",
    "_with_understanding": "app.services.ask.followups.turn_clarification",
    "_year_found_elsewhere": "app.services.ask.answers.turn_search",
    "age_indicator_changes": "app.services.ask.followups.turn_measure_changes",
    "age_only_changes": "app.services.ask.followups.turn_measure_changes",
    "alternative_by_words": "app.services.ask.followups.turn_region_changes",
    "asked_by_name": "app.services.ask.followups.turn_subject",
    "asks_new_numbers": "app.services.ask.followups.turn_inheritance",
    "asks_new_view": "app.services.ask.followups.turn_measure_changes",
    "chat_reply": "app.services.ask.turns.turn_summary",
    "compare_region_changes": "app.services.ask.followups.turn_region_changes",
    "composition_request": "app.services.ask.followups.turn_region_changes",
    "detail_request": "app.services.ask.turns.turn_summary",
    "extract": "app.services.ask.followups.turn_restatement",
    "inherit": "app.services.ask.followups.turn_inheritance",
    "inherited_question": "app.services.ask.followups.turn_inheritance",
    "is_choice_reply": "app.services.ask.followups.turn_clarification",
    "latest_changes": "app.services.ask.followups.turn_measure_changes",
    "lead": "app.services.ask.turns.turn_summary",
    "load": "app.services.ask.turns.turn_state",
    "log_turn": "app.services.ask.turns.turn_state",
    "lost_measures": "app.services.ask.followups.turn_measure_requests",
    "measure_questions": "app.services.ask.followups.turn_measure_requests",
    "members_apart": "app.services.ask.followups.turn_region_changes",
    "members_together": "app.services.ask.followups.turn_region_changes",
    "names_indicator": "app.services.ask.followups.turn_subject",
    "names_other_statistics": "app.services.ask.followups.turn_subject",
    "next_state": "app.services.ask.turns.turn_state",
    "order_changes": "app.services.ask.followups.turn_measure_changes",
    "other_subject_question": "app.services.ask.followups.turn_subject",
    "out_of_range_period": "app.services.ask.followups.turn_region_changes",
    "parse_delta": "app.services.ask.followups.turn_restatement",
    "parse_requests": "app.services.ask.turns.turn_summary",
    "parse_restate": "app.services.ask.followups.turn_restatement",
    "period_length_reply": "app.services.ask.followups.turn_measure_changes",
    "pick_region": "app.services.ask.followups.turn_region_changes",
    "picks_all": "app.services.ask.followups.turn_region_changes",
    "pointed_region_changes": "app.services.ask.followups.turn_region_changes",
    "rank_question": "app.services.ask.followups.turn_measure_requests",
    "rank_scope_changes": "app.services.ask.followups.turn_measure_changes",
    "ranked_regions": "app.services.ask.followups.turn_region_changes",
    "ratio_followup": "app.services.ask.followups.turn_measure_changes",
    "recent_trend_reply": "app.services.ask.followups.turn_measure_changes",
    "region_list_question": "app.services.ask.followups.turn_subject",
    "region_only_changes": "app.services.ask.followups.turn_region_changes",
    "region_split_changes": "app.services.ask.followups.turn_region_changes",
    "report_text": "app.services.ask.turns.turn_summary",
    "restate": "app.services.ask.followups.turn_restatement",
    "restate_outcome": "app.services.ask.followups.turn_restatement",
    "said_other_subject": "app.services.ask.followups.turn_subject",
    "same_number": "app.services.ask.answers.turn_answer_merge",
    "save": "app.services.ask.turns.turn_state",
    "says_context": "app.services.ask.followups.turn_subject",
    "searchable_after": "app.services.ask.answers.turn_search",
    "sex_only_changes": "app.services.ask.followups.turn_measure_changes",
    "sex_split_changes": "app.services.ask.followups.turn_measure_changes",
    "sex_split_question": "app.services.ask.followups.turn_measure_changes",
    "sex_view_changes": "app.services.ask.followups.turn_measure_changes",
    "source_request": "app.services.ask.turns.turn_summary",
    "split_talk": "app.services.ask.turns.turn_summary",
    "state_text": "app.services.ask.turns.turn_summary",
    "summary_request": "app.services.ask.turns.turn_summary",
    "survey_switch": "app.services.ask.followups.turn_inheritance",
    "table_question": "app.services.ask.turns.turn_summary",
    "talk_summary_words": "app.services.ask.turns.turn_summary",
    "turn_writer": "app.services.ask.turns.turn_state",
    "ungrounded": "app.services.ask.answers.turn_table_values",
    "unit_scope_changes": "app.services.ask.followups.turn_inheritance",
    "verify_restate": "app.services.ask.followups.turn_restatement",
    "versus_changes": "app.services.ask.followups.turn_region_changes",
    "wants_other_statistics": "app.services.ask.followups.turn_subject",
    "wants_table_list": "app.services.ask.turns.turn_summary",
    "whole_talk_summary_request": "app.services.ask.turns.turn_summary",
    "why_request": "app.services.ask.turns.turn_summary",
    "without_inherited": "app.services.ask.followups.turn_inheritance",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
