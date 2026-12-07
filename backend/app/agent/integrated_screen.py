"""통합판(agent/integrated.py) → 지금 화면의 /ask 응답 (exp/integrated-1206).

askflow/legacy.py 의 handle 과 같은 일을 통합판에 대해 한다:
- 세션 잠금 · 로그인 주인 확인 · 보고서 말은 기존 보고서 에이전트로
- 기다리는 동안 처리 단계(progress) · 관리 화면 처리 흐름(flow) · LLM 호출 기록
- 응답을 화면 모양으로: 상태 · 되묻기 선택지 · 조건 칩 · 통계표 카드 · 출처 · 차트
- 대화 기록 저장 (로그인 사용자의 대화 목록 · 턴)

통합판의 대화 기억(앞 턴 · 조회 결과)은 integrated 안(메모리)에 있다. 서버를 다시 켜면 앞
대화는 새로 시작한 것처럼 된다 (화면의 대화 기록은 DB 에 남는다).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from app.askflow import legacy as askflow_legacy
from app.askflow import respond
from app.askflow import session as askflow_session

logger = logging.getLogger(__name__)

# 통합판 상태 → 화면 상태. 화면은 ok(수치 답 · 차트) · tables(표 안내)만 따로 그리고,
# 나머지는 답 말풍선 + 선택지 · 관련 표로 그린다
STATUS = {
    "ok": "ok",
    "chart": "ok",
    "tables": "tables",
    "clarify": "clarify",
    "chat": "chat",
    "refuse": "out_of_scope",
    "concept": "concept",
    "no_table": "failed",
    "needs": "clarify",
    "failed": "failed",
}
REQUEST_TYPE = {"new": "new", "followup": "change", "clarify_reply": "reply"}
OPTION_MARK = re.compile(r"^\s*(?:[-*•·]|\d+[.)])\s+")


async def handle(
    session_id: str | None, question: str, user_id: int | None, *, listed: bool = True
) -> dict[str, Any]:
    """listed=False: 보고서 에이전트가 따로 조회할 때 (ask_stat). 보고서 말로 넘기지 않고,
    지난 대화 목록에 남기지 않으며, 자기 점검을 돌리지 않는다"""
    from app.agent import integrated, integrated_reflect, report_offer, report_router
    from app.services import ask_session, flow, indicators, llm_calls

    sid = session_id or askflow_session.new_id()
    steps = flow.start()
    calls = llm_calls.start()
    async with ask_session._lock(sid):  # noqa: SLF001
        legacy, expired = await ask_session._load(sid) if session_id else (None, False)  # noqa: SLF001
        moved = legacy is not None and not ask_session.same_owner(legacy, user_id)
        if moved:
            sid, legacy, expired = askflow_session.new_id(), None, False
        # 보고서 말은 기존 보고서 에이전트로 (askflow/legacy.py 와 같은 판단)
        if listed and report_router.wants(question, legacy):
            standalone_stat = bool(
                report_router.STAT_REQUEST.search(question)
                and await asyncio.to_thread(indicators.find_in_text, question)
            )
            if report_router.wants(question, legacy, standalone_stat=standalone_stat):
                return await ask_session._agent_turn(  # noqa: SLF001
                    sid, legacy, question, user_id, steps, calls, expired, moved
                )

        got = await integrated.handle(sid, question, user_id, screen=True)
        res = await asyncio.to_thread(to_screen, got)
        for stage, result, detail in _flow_lines(got):  # 관리 화면 처리 흐름 (디버깅)
            flow.add(stage, result, detail)

        notes = [res.get("notice")]
        if expired:
            notes.insert(0, "시간이 지나 이전 조건이 초기화됐습니다.")
        if moved:
            notes.insert(0, "로그인 상태가 바뀌어 새 대화로 시작했습니다.")
        res["notice"] = " ".join(n for n in notes if n) or None

        prev = legacy or {}
        after = {
            **prev,
            "conditions": {},
            "sources": {},
            "turn_no": (prev.get("turn_no") or 0) + 1,
            "user_id": user_id,
            "last": {"status": res["status"], "question": res["question"]},
        }
        report_offer.update(legacy, res, after, user_id)
        res["trace"]["flow"] = list(steps)
        res["trace"]["llm_calls"] = list(calls)
        await ask_session._save(sid, after, res, legacy, question, user_id, listed)  # noqa: SLF001
        if not listed:
            return res
        # 자기 점검은 저장 뒤에, 뒤에서 (INTEGRATED_REFLECT).
        # 저장된 응답에는 reflect_id 를 넣지 않는다
        res["reflect_id"] = integrated_reflect.start(
            got, to_screen, _saver(res.get("turn_id"), sid, user_id)
        )
    return res


def _saver(turn_id: int | None, sid: str, user_id: int | None):
    """고친 답으로 그 턴의 대화 저장(app.chat_turns)을 바꾸는 함수 (로그인 턴만, D3).
    처음 답은 flow 에 '자기 점검' 줄로 남긴다"""
    if turn_id is None or user_id is None:
        return None

    async def save(answer: dict[str, Any], note: str, first: str) -> None:
        import json

        from sqlalchemy import text

        from app.core.db import engine
        from app.services import ask_session, conversations
        from app.services.log_redaction import mask, redact

        step = [
            {
                "stage": "자기 점검",
                "result": "revised",
                "detail": f"{note} / 처음 답: {first[:300]}",
            }
        ]
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "update app.chat_turns set status = :status, answer = :answer,"
                    " response = cast(:response as jsonb),"
                    " flow = (case when jsonb_typeof(flow) = 'array' then flow"
                    " else '[]'::jsonb end) || cast(:step as jsonb)"
                    " where id = :tid and session_id = :sid and user_id = :uid"
                ),
                {
                    "status": answer.get("status"),
                    "answer": mask(ask_session.lead(answer.get("answer") or "")),
                    "response": json.dumps(
                        redact(conversations.replay(answer)), ensure_ascii=False, default=str
                    ),
                    "step": json.dumps(redact(step), ensure_ascii=False),
                    "tid": turn_id,
                    "sid": sid,
                    "uid": user_id,
                },
            )

    return save


def to_screen(got: dict[str, Any]) -> dict[str, Any]:
    """integrated.handle(screen=True) 결과 → AskResponse 모양"""
    states: dict[str, Any] = got.get("engine_states") or {}
    status = STATUS.get(got["status"], "failed")
    sources: list[dict[str, Any]] = []
    # 이번 턴 조회의 표 + 이번 턴에 차트 · 계산으로 다시 쓴 앞 턴 결과의 표 (12/07)
    found = [s for st in states.values() for s in respond._sources(st)]  # noqa: SLF001
    for s in [*found, *(got.get("reused_sources") or [])]:
        if all(s["tbl_id"] != x["tbl_id"] for x in sources):
            sources.append(s)
    ask = got.get("ask") or {}
    clarification = (
        {
            "kind": "route",
            "prompt": ask.get("ask") or "",
            "options": [str(o) for o in ask.get("options") or []],
        }
        if status == "clarify" and ask
        else None
    )
    answer = got["answer"]
    if clarification and clarification["options"]:
        answer = _drop_option_lines(answer, clarification["options"])
    return {
        "session_id": got["session_id"],
        "question": got["question"],
        "status": status,
        "answer": answer,
        "full_answer": True,  # 답 쓰기(Sonnet)가 쓴 글을 나누지 않고 그대로 (표 · 목록 포함)
        "parsed": {},
        "result": {"status": status, "flow": "integrated", "route": got.get("route")},
        "sources": sources if status == "ok" else [],
        "chart": got.get("chart"),
        "charts": got.get("charts"),
        "request_type": "chart"
        if got["status"] == "chart"
        else REQUEST_TYPE.get(got.get("relation") or "new", "new"),
        "applied": _applied(states) if status == "ok" else [],
        # 검정 · 예측 결과 그림(정규분포 곡선 등). 옛 경로 answer.analysis 와 같은 모양
        "analysis": _analysis(states) if status == "ok" else None,
        # '이렇게 구했어요': 필요한 값 · 고른 표와 칸 · 연산 기록 (agent.integrated._provenance).
        # 되묻거나 못 낸 턴에도 보인다 (12/07 세진: 무엇을 찾고 무엇을 못 찾았는지가 보이게)
        "provenance": got.get("provenance") or None,
        "tables": _tables(status, states, sources, got),
        "clarification": clarification,
        "trace": {"integrated": got.get("trace") or {}},
        # 보고서(인사이트 보고서, services/insight_report)에 담을 조회 결과. 수치로 답했을 때만
        **_report_data(status, got),
    }


def _analysis(states: dict[str, Any]) -> list[dict[str, Any]] | None:
    """조회마다 엔진이 낸 검정 · 예측 결과(facts.shown[].meta)를 그림 묶음으로 모은다.
    그림(svg)은 엔진 쪽 stat_viz 가 그리고, 여기서는 모으기만 한다"""
    from app.askflow import stat_viz

    found: list[dict[str, Any]] = []
    for st in states.values():
        found += stat_viz.analyses(((st or {}).get("facts") or {}).get("shown") or [])
    return found or None


def _report_data(status: str, got: dict[str, Any]) -> dict[str, Any]:
    from app.services import insights

    lookups = got.get("lookups") or []
    if status != "ok" or not insights.facts_of(lookups):
        return {"reportable": False, "unreportable": None}
    return {
        "reportable": True,
        "unreportable": None,
        "report_data": {"kind": "integrated", "lookups": lookups},
    }


def _drop_option_lines(answer: str, options: list[str]) -> str:
    """되묻기 선택지는 화면이 버튼으로 그린다. 답 글에 같은 선택지를 목록으로 다시 쓴 줄은 뺀다"""
    picked = {o.strip() for o in options}
    kept = [
        line
        for line in answer.split("\n")
        if OPTION_MARK.sub("", line).strip().strip("*") not in picked
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _applied(states: dict[str, Any]) -> list[dict[str, Any]]:
    """조회마다 계획이 적은 조건 칩(지역 · 기간 · 성별)을 모아 이름별로 합친다"""
    merged: dict[str, dict[str, Any]] = {}
    for st in states.values():
        if not (st.get("facts") or {}).get("shown"):
            continue
        try:
            chips = askflow_legacy.applied(st)
        except Exception:  # 칩 때문에 답이 깨지지 않게
            logger.exception("조건 칩 만들기 실패")
            continue
        for chip in chips:
            have = merged.get(chip["name"])
            if have is None:
                merged[chip["name"]] = dict(chip)
            elif chip["value"] not in have["value"].split(" · "):
                have["value"] = f"{have['value']} · {chip['value']}"
                if chip["source"] == "user":
                    have["source"] = "user"
    return list(merged.values())


def _tables(
    status: str, states: dict[str, Any], sources: list[dict[str, Any]], got: dict[str, Any]
) -> dict[str, Any] | None:
    """화면의 통계표 카드. 수치 답: 답에 쓴 표 + 나머지 후보는 관련 표.
    표 안내 · 답하지 못함: 고른 표와 후보"""
    candidates: list[str] = []
    for st in states.values():
        pick = st.get("pick") or {}
        for t in [pick.get("tbl_id"), *(pick.get("fallback") or [])]:
            if t and t not in candidates:
                candidates.append(t)
    if status == "ok":
        used = [s["tbl_id"] for s in sources]
        ids, rest = used, [t for t in candidates if t not in used][:6]
    elif status in ("tables", "failed"):
        ids, rest = candidates, []
    else:
        return None
    cards = [c for c in (askflow_legacy._card(t) for t in ids) if c]  # noqa: SLF001
    related = [c for c in (askflow_legacy._card(t) for t in rest) if c]  # noqa: SLF001
    if not cards and not related:
        return None
    return {
        "status": "ok",
        "answer": got["answer"] if status == "tables" else "",
        "parsed": {},
        "clarify": None,
        "notice": None,
        "recommendations": cards,
        "related": related,
    }


def _flow_lines(got: dict[str, Any]) -> list[tuple[str, str, str]]:
    """관리 화면 처리 흐름에 남길 한 줄씩: 갈래 · 조회 담당 도구 · 답 쓰기"""
    trace = got.get("trace") or {}
    route = trace.get("route") or {}
    lines = [
        (
            "갈래 고르기",
            f"{route.get('route')} · {route.get('relation')} ({route.get('by')})",
            "",
        )
    ]
    for o in trace.get("agent_tools") or []:
        result = o.get("error") or o.get("status") or o.get("text") or ""
        detail = o.get("input") or o.get("label") or ""
        if o.get("restated"):
            detail = f"{detail} → {o['restated']}"
        lines.append((f"{o.get('tool')} {o.get('id')}", str(result)[:80], str(detail)[:300]))
    writer = trace.get("writer") or {}
    lines.append(("답 쓰기", str(writer.get("model")), str(writer.get("checks") or "")[:300]))
    return lines
