"""세션 이력으로 기존 답을 재사용하고 보고서 요청을 실행한다."""

from __future__ import annotations

from app.services.ask import ask_session
from app.services.ask.turns import turn_request_kinds, turn_state
from app.services.observability import flow, progress


def _reuse(state: dict, answer: str, chart: dict | None, request_type: str) -> dict:
    last = state["last"]
    return {
        "summary": last.get("summary"),
        "status": last.get("status"),
        "answer": answer,
        "parsed": state["conditions"],
        "result": {"status": last.get("status"), "reused": True},
        "sources": last.get("sources") or [],
        "chart": chart,
        "request_type": request_type,
        "trace": {},
    }


def _unclear(state: dict, reason: str) -> dict:
    return {
        "status": "unclear",
        "answer": f"{reason} 바꿀 조건을 다시 말씀해 주세요 (예: 서울도 같이, 2022년만, 남자만).",
        "parsed": state["conditions"],
        "result": {"status": "unclear", "reason": reason},
        "sources": [],
        "chart": None,
        "request_type": turn_request_kinds.UNCLEAR,
        "trace": {},
    }


def _chat_answer(state: dict | None, reply: str) -> dict:
    return {
        "status": "chat",
        "answer": reply,
        "parsed": (state or {}).get("conditions") or {},
        "result": {"status": "chat"},
        "sources": [],
        "chart": None,
        "request_type": ask_session.CHAT,
        "trace": {},
    }


async def _agent_turn(
    sid: str,
    state: dict | None,
    question: str,
    user_id: int | None,
    steps: list,
    calls: list,
    expired: bool,
    moved: bool,
) -> dict:
    """보고서 경로 (명세서 7장). 앞 질문의 조건은 그대로 둬서 다음 통계 질문이 이어진다"""
    from app.agent import report_agent

    progress.now(progress.REPORT)
    res = await report_agent.run(question, sid, state, user_id)
    mine = res.pop("report_agent_state")
    prev = state or {}
    turn_no = (prev.get("turn_no") or 0) + 1
    before = prev.get("report_agent") or {}
    after = {
        **prev,
        "turn_no": turn_no,
        "user_id": user_id,
        "report_agent": {**before, **mine, "last_turn": turn_no},
    }
    notes = []
    if expired:
        notes.append("시간이 지나 이전 조건이 초기화됐습니다.")
    if moved:
        notes.append("로그인 상태가 바뀌어 새 대화로 시작했습니다.")
    record = res["trace"]["report_agent"]
    flow.add(
        "보고서 에이전트",
        record["end"],
        " → ".join(str(x.get("action")) for x in record["steps"]) or "-",
    )
    res.update(
        session_id=sid, applied=[], notice=" ".join(notes) or None, figure=None, reportable=False
    )
    res["trace"]["flow"] = list(steps)
    res["trace"]["llm_calls"] = list(calls)
    await turn_state._save(sid, after, res, state, question, user_id)
    return res
