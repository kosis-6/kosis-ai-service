"""대화 조건과 차트 보기, 세션 저장 및 대화 이력을 관리한다."""

from __future__ import annotations

import contextlib
import copy
import json
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.services.ask import ask_session, conversations
from app.services.ask import conditions as ask_conditions
from app.services.ask.followups import turn_clarification, turn_region_changes, turn_subject
from app.services.ask.turns import turn_request_kinds, turn_summary
from app.services.memory_cache import MISSING
from app.services.observability.log_redaction import mask, redact
from app.services.presentation import charts, display
from app.services.retrieval import table_guide


def next_state(state: dict | None, question: str, res: dict, sources: dict) -> dict:
    prev = state or {}
    turn_no = (prev.get("turn_no") or 0) + 1
    if (res.get("trace") or {}).get("instruction_request"):
        return {"conditions": {}, "sources": {}, **prev, "turn_no": turn_no}
    recent = [*(prev.get("recent") or []), question][-ask_session.RECENT :]
    if res.get("clarification"):
        before = prev.get("pending") or {}
        again = (
            before.get("missing") == "question_clarification"
            and before.get("original_question") == res["question"]
        )
        return {
            **prev,
            "clarification_context": prev.get("clarification_context")
            or {
                "conditions": prev.get("conditions") or {},
                "sources": prev.get("sources") or {},
            },
            "conditions": {},
            "sources": {},
            "pending": {
                "missing": "question_clarification",
                "original_question": res["question"],
                "clarification": res["clarification"],
                "count": (before.get("count") or 1) + 1 if again else 1,
            },
            "recent": recent,
            "turn_no": turn_no,
        }
    if res.get("request_type") in (
        turn_request_kinds.CHART,
        turn_request_kinds.SUMMARY,
        ask_session.DETAIL,
        ask_session.SOURCE,
    ):
        last = {**prev["last"], "chart": res.get("chart") or prev["last"].get("chart")}
        return {**prev, "last": last, "recent": recent, "turn_no": turn_no}
    if res.get(ask_session.ASK_INDICATOR):
        pending = {"missing": "indicator", "place": res[ask_session.ASK_INDICATOR]}
        return {**prev, "pending": pending, "recent": recent, "turn_no": turn_no}
    if res.get("request_type") in (turn_request_kinds.UNCLEAR, ask_session.CHAT):
        return {**prev, "recent": recent, "turn_no": turn_no}
    if res.get("status") in (ask_session.TABLES, *table_guide.REFUSED):
        parsed = res.get("parsed") or {}
        numeric = (
            res.get("status") == ask_session.TABLES
            and res.get("request_type")
            in (turn_request_kinds.NEW, turn_request_kinds.CHANGE, turn_request_kinds.REPLY)
            and parsed.get("type") not in ask_conditions.NO_CONDITIONS
            and (parsed.get("term") or parsed.get("indicator"))
        )
        if numeric:
            parsed = turn_subject.asked_by_name(res.get("question") or question, parsed)
        found = res.get("tables")
        last = {
            "question": res.get("question") or question,
            "status": res.get("status"),
            "answer": res.get("answer") or "",
            "sources": [],
            "chart": None,
        }
        return {
            "conditions": ask_conditions.effective(parsed, {}) if numeric else {},
            "sources": sources if numeric else {},
            "last": last,
            "history": [*(prev.get("history") or []), turn_summary.answer_line(last)][
                -turn_summary.HISTORY :
            ],
            "answered": prev.get("answered") or [],
            "pending": {
                "missing": "table",
                "options": turn_clarification.table_choice_options(found),
                "original_question": res.get("question"),
                "parsed": res.get("parsed") or {},
            }
            if table_guide.waiting_choice(found)
            else None,
            "search_session": (found or {}).get("session_id")
            or res.get("search_session")
            or prev.get("search_session"),
            "recent": recent,
            "turn_no": turn_no,
            **_kept_report_agent(prev),
        }
    asked = res.get("question") or question
    parsed = res.get("parsed") or {}
    if res.get("status") in ask_session.UNCOMPUTED:
        parsed = turn_subject.asked_by_name(asked, parsed)
    conditions = ask_conditions.effective(parsed, res.get("result") or {})
    if unconfirmed := conditions.pop("ungrounded_region", None):
        conditions["regions"] = [r for r in conditions.get("regions") or [] if r != unconfirmed]
        if conditions.get("sido") == unconfirmed:
            conditions.pop("sido")
    last = {
        "question": asked,
        "status": res.get("status"),
        "answer": res.get("answer") or "",
        "sources": res.get("sources") or [],
        "chart": res.get("chart"),
        "summary": res.get("summary"),
    }
    if split_by := (res.get("result") or {}).get("split_by"):
        last["split_by"] = split_by  # 그림 바꾸기 안내가 값이 여럿인 답을 알게 (redraw)
    if shown := display.rows(res.get("result") or {}):
        last["display_rows"] = shown
        if original_answer := res.get("display_base"):
            last["display_base"] = original_answer
    if ranked := turn_region_changes.ranked_regions(res.get("result") or {}):
        last["ranked"] = ranked  # 순위 뒤 '거기는?'이 가리키는 1위 지역 (공동 1위면 모두)
    answered = [*(prev.get("answered") or [])]
    if entry := turn_summary.answered_entry(res, turn_summary.answer_line(last)):
        answered.append(entry)
    return {
        "conditions": conditions,
        "sources": sources,
        "last": last,
        "history": [*(prev.get("history") or []), turn_summary.answer_line(last)][
            -turn_summary.HISTORY :
        ],
        "answered": answered[-turn_summary.HISTORY :],
        "pending": turn_clarification.pending_of(res.get("result") or {}, asked),
        "search_session": prev.get("search_session"),
        "recent": recent,
        "turn_no": turn_no,
        **_kept_report_agent(prev),
    }


def _kept_report_agent(prev: dict) -> dict:
    """보고서 에이전트 · 제안 상태(제안했음 · 거절함 · 본 지표 · 보고서 번호)는 다음 답에도 옮긴다.
    답변 불가 · 표 안내처럼 보고서에 못 담는 답 뒤에도 남아야 거절한 제안이 다시 뜨지 않는다
    (담을 수 있는 답은 report_offer.update 가 다시 합쳐 넣는다)"""
    return {"report_agent": prev["report_agent"]} if prev.get("report_agent") else {}


def _key(session_id: str) -> str:
    return f"ask:{session_id}"


async def _load(session_id: str) -> tuple[dict | None, bool]:
    try:
        return await ask_session.load(session_id, ask_session.now())
    except (SQLAlchemyError, OSError):
        ask_session.logger.exception("대화 상태 읽기 실패")
        return None, False


def _show_chart_as(state: dict, view: str | None) -> None:
    """직전 차트를 화면에서 고른 보기로 둔다. 그 차트로 그릴 수 없는 보기는 버린다"""
    last = state.get("last") or {}
    if view and (chart := last.get("chart")) and charts.view_fits(chart, view):
        last["chart"] = {**chart, "view": view}


async def _restore_chart_view(sid: str, state: dict, user_id: int) -> None:
    last = state.get("last") or {}
    if not last.get("chart"):
        return
    try:
        # 차트 보기는 캐시된 대화 상태와 별도로 저장되므로 원본 턴에서 읽는다.
        view = await conversations.chart_view(user_id, sid, state.get("turn_no") or 0, last)
        _show_chart_as(state, view)
    except (SQLAlchemyError, OSError):
        ask_session.logger.exception("직전 차트 보기 읽기 실패")


async def _save(
    sid: str,
    after: dict,
    res: dict,
    before: dict | None,
    question: str,
    user_id,
    listed: bool = True,
) -> None:
    continuing = user_id is not None and before is not None
    try:
        async with ask_session.turn_writer(sid, user_id, continuing) as conn:
            if conn is None:
                # 이어 가는 대화를 답을 만드는 사이 사용자가 지웠다. 그대로 저장하면 같은 ID로
                # 다시 생겨 지운 대화가 목록에 되살아난다
                ask_session.logger.info("답을 만드는 사이 지운 대화라 저장하지 않음")
                return
            turn_no = after.get("turn_no") or 1
            turn_id = await ask_session.log_turn(
                sid, user_id, turn_no, question, res, before, after, conn
            )
            last = after.get("last") or {}
            if user_id is not None and res.get("chart") and last.get("chart") is res["chart"]:
                last["chart_turn_id"] = turn_id
            await ask_session.save(sid, after, conn)
            if user_id is not None and listed:  # 보고서 에이전트의 따로 조회는 목록에 남기지 않는다
                await conversations.touch(sid, user_id, question, conn)
        if user_id is not None:
            res["turn_id"] = turn_id  # 저장이 끝난 로그인 답만 보고서에 담을 수 있다
    except (SQLAlchemyError, OSError):
        ask_session.STATE_CACHE.delete(sid)  # 되돌린 저장을 캐시에 남기지 않는다
        ask_session.logger.exception("대화 상태 저장 실패")


@contextlib.asynccontextmanager
async def turn_writer(session_id: str, user_id: int | None, continuing: bool):
    """한 턴의 저장(상태 · 턴 기록 · 대화 목록)을 트랜잭션 하나로 → 연결, 지운 대화면 None.
    이어 가는 대화는 대화 행을 잠근다(for update). 지우기(conversations.delete)도 대화 행부터
    지우므로 둘이 겹치면 한쪽이 끝날 때까지 기다린다: 지우기가 먼저면 행이 없어 저장하지 않고,
    저장이 먼저면 지우기가 새 턴까지 함께 지운다"""
    from app.core.db import engine

    async with engine.begin() as conn:
        if continuing and not await _conversation_held(conn, session_id, user_id):
            yield None
        else:
            yield conn


async def _conversation_held(conn, session_id: str, user_id: int | None) -> bool:
    held = await conn.execute(
        text(
            "select 1 from app.conversations where session_id = :sid and user_id = :uid for update"
        ),
        {"sid": session_id, "uid": user_id},
    )
    if held.first():
        return True
    # 대화 행이 처음부터 없는 대화(첫 턴의 목록 저장이 실패함)는 상태가 남아 있으면 이어 간다.
    # 지운 대화는 상태도 함께 지워졌다
    state = await conn.execute(
        text("select 1 from app.chat_sessions where session_id = :k"), {"k": _key(session_id)}
    )
    return state.first() is not None


@contextlib.asynccontextmanager
async def _within(conn=None):
    """conn이 있으면 그 트랜잭션 안에서, 없으면 새 트랜잭션으로"""
    if conn is not None:
        yield conn
        return
    from app.core.db import engine

    async with engine.begin() as own:
        yield own


def keeps_for(state: dict) -> timedelta:
    return ask_session.TURNS_FOR if state.get("user_id") is not None else ask_session.SESSION_FOR


async def load(session_id: str, at: datetime) -> tuple[dict | None, bool]:
    cached = ask_session.STATE_CACHE.get(session_id)
    if cached is not MISSING:
        slots, updated_at = cached
    else:
        from app.core.db import engine
        from app.services.ask import dialog

        async with engine.begin() as conn:
            await dialog._ensure(conn)
            row = (
                await conn.execute(
                    text("select slots, updated_at from app.chat_sessions where session_id = :k"),
                    {"k": _key(session_id)},
                )
            ).first()
        if row is None or not isinstance(row.slots, dict) or "conditions" not in row.slots:
            return None, False
        slots, updated_at = row.slots, row.updated_at
        ask_session.STATE_CACHE.set(session_id, (slots, updated_at))
    if at - updated_at > keeps_for(slots):
        return None, True
    return copy.deepcopy(slots), False


async def save(session_id: str, state: dict, conn=None) -> None:
    from app.services.ask import dialog

    async with _within(conn) as conn:
        await dialog._ensure(conn)
        await conn.execute(
            text(dialog.UPSERT),
            {
                "session_id": _key(session_id),
                "status": (state.get("last") or {}).get("status"),
                "family_id": None,
                "slots": json.dumps(state, ensure_ascii=False, default=str),
                "asked": None,
                "turns": 0,
            },
        )
        await conn.execute(
            text(
                "delete from app.chat_sessions where session_id like 'ask:%' and ("
                " (slots->>'user_id' is null and updated_at < now() - interval '1 day')"
                " or updated_at < now() - make_interval(days => :days))"
            ),
            {"days": ask_session.TURNS_FOR.days},
        )
    ask_session.STATE_CACHE.set(session_id, (copy.deepcopy(state), ask_session.now()))


async def log_turn(
    session_id: str,
    user_id: int | None,
    turn_no: int,
    question: str,
    res: dict,
    before: dict | None,
    after: dict,
    conn=None,
) -> int | None:
    """질문 하나를 app.chat_turns에 남기고 그 행의 id를 돌려준다"""
    result = res.get("result") or {}
    async with _within(conn) as conn:
        row = await conn.execute(
            text(
                "insert into app.chat_turns (session_id, user_id, turn_no, message, request_type,"
                " status, conditions_before, conditions_after, sources, tbl_id, recomputed, answer,"
                " response, flow)"
                " values (:session_id, :user_id, :turn_no, :message, :request_type, :status,"
                " cast(:before as jsonb), cast(:after as jsonb), cast(:sources as jsonb),"
                " :tbl_id, :recomputed, :answer, cast(:response as jsonb), cast(:flow as jsonb))"
                " returning id"
            ),
            {
                "session_id": session_id,
                "user_id": user_id,
                "turn_no": turn_no,
                "message": mask(question),
                "request_type": res.get("request_type"),
                "status": res.get("status"),
                "before": json.dumps(
                    redact((before or {}).get("conditions")), ensure_ascii=False, default=str
                ),
                "after": json.dumps(
                    redact(after.get("conditions")), ensure_ascii=False, default=str
                ),
                "sources": json.dumps(redact(after.get("sources")), ensure_ascii=False),
                "tbl_id": result.get("tbl_id"),
                "recomputed": not result.get("reused")
                and res.get("request_type") != turn_request_kinds.UNCLEAR,
                "answer": mask(turn_summary.lead(res.get("answer") or "")),
                "response": json.dumps(
                    redact(conversations.replay(res)), ensure_ascii=False, default=str
                ),
                "flow": json.dumps(
                    redact((res.get("trace") or {}).get("flow")), ensure_ascii=False, default=str
                ),
            },
        )
        turn_id = row.scalar()
        await conn.execute(
            text("delete from app.chat_turns where created_at < :cutoff"),
            {"cutoff": ask_session.now() - ask_session.TURNS_FOR},
        )
    return turn_id
