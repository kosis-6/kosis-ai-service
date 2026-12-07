"""통합판 자기 점검 (12/06 세진: 통합판 끝에서 한 번 점검,
문제면 조회 담당에게 힌트를 주고 한 번만 다시).

설계: docs/askflow/자기점검_통합판_설계_2026-12-06.md
- 첫 답(integrated.handle)은 그대로 나가고, 점검 · 다시 돌기는 뒤에서
  (start → GET /ask/reflect/{id})
- 점검 LLM 은 llm.chat_json(node 없음) → 기본 LLM(Qwen). 숫자를 만들지 않는다
- 코드는 근거 모으기 · 모양 검사(reflect.tidy) · 응답 모양만
- 다시 돌기: retry answer → 답 쓰기만 다시 / retry lookup → 세션 사본에서 조회부터 다시
- 세션 기록은 그 사이 다음 말이 없을 때만 고친 턴으로 바꾼다 (D4)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

from app.agent import integrated
from app.askflow import reflect
from app.askflow.llm import chat_json
from app.prompts import integrated as prompt

logger = logging.getLogger(__name__)

ENABLED = os.environ.get("INTEGRATED_REFLECT", "0") == "1"
CHECKED = ("ok", "failed")  # 수치 갈래의 답 · 답하지 못함만 (되묻기 · 차트만 · 표 안내 등은 안 함)
MAX_ENGINE = 6  # 근거에 넣는 엔진 결과 수
TOOL_CHARS = 400
KEEP = 600  # 작업 상태를 들고 있는 초 (legacy 와 같게)

_jobs: dict[str, dict[str, Any]] = {}
_tasks: set = set()  # 끝나기 전에 사라지지 않게 잡아 둠


def due(got: dict[str, Any]) -> bool:
    return (
        got.get("route") == "numeric"
        and got.get("status") in CHECKED
        and isinstance(got.get("_reflect"), dict)
    )


# ── 근거 ─────────────────────────────────────────────────────────────


def _tool_line(o: dict[str, Any]) -> str:
    rid, tool = o.get("id"), o.get("tool")
    if tool == "query_statistics":
        line = f"- {rid} query_statistics: 넘긴 질문 「{o.get('input')}」 → 상태 {o.get('status')}"
        if o.get("restated"):
            line += f" · 엔진이 다시 쓴 질문 「{o['restated']}」"
        for key in ("error", "problems", "why", "needs"):
            if o.get(key):
                line += f" · {key}: {json.dumps(o[key], ensure_ascii=False, default=str)}"
        return line[: TOOL_CHARS * 2]
    rest = {k: v for k, v in o.items() if k not in ("id", "tool", "results")}
    return f"- {rid} {tool}: " + json.dumps(rest, ensure_ascii=False, default=str)[:TOOL_CHARS]


def _passed_lines(o: dict[str, Any]) -> list[str]:
    """엔진 결과 중 답 쓰기에 실제로 넘어간 칸 (engine.result 는 결과마다 앞 몇 칸만 넘긴다)"""
    out = []
    for r in o.get("results") or []:
        cells = r.get("cells") or []
        more = r.get("more") or 0
        span = f" ({cells[0]['where']} … {cells[-1]['where']})" if cells else ""
        out.append(
            f"- {r.get('label')}: 답 쓰기에 넘긴 칸 {len(cells)} / 전체 {len(cells) + more}{span}"
            + (" — 나머지는 넘기지 않음" if more else "")
        )
    return out


def evidence(got: dict[str, Any], history: list[dict[str, Any]]) -> str:
    """점검 LLM 에 줄 글. history: 이 턴 앞까지의 세션 기록"""
    r = got["_reflect"]
    route = r["route"]
    tools = (got.get("trace") or {}).get("agent_tools") or []
    lines = [
        f"[오늘] {date.today().isoformat()}",
        f"[앞 대화]\n{integrated._history_text({'history': history})}",  # noqa: SLF001
        f"[지금 사용자 말] {got.get('question')}",
        f"[갈래] {route.route} · {route.relation}",
        "\n[조회 담당 도구 기록]",
        *[_tool_line(o) for o in tools],
    ]
    if r.get("done"):
        lines.append(f"[조회 담당의 끝 결정] {json.dumps(r['done'], ensure_ascii=False)}")
    by_id = {o.get("id"): o for o in tools}
    for rid, st in list((r.get("engine_states") or {}).items())[:MAX_ENGINE]:
        lines.append(f"\n[엔진 결과 {rid}]")
        lines += reflect.engine_lines(st)
        passed = _passed_lines(by_id.get(rid) or {})
        if passed:
            lines.append("[답 쓰기에 넘어간 칸]")
            lines += passed
    lines.append(f"\n[답 (상태 {got.get('status')})]\n{got.get('answer') or ''}")
    checks = ((got.get("trace") or {}).get("writer") or {}).get("checks")
    if checks:
        lines.append(f"[답 검사] {json.dumps(checks, ensure_ascii=False)}")
    return "\n".join(lines)


async def check(got: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    text = await asyncio.to_thread(evidence, got, history)  # 표 이름을 DB 에서 읽는다
    res = await chat_json(prompt.REFLECT, text, prompt.REFLECT_SCHEMA, effort="low")
    return {**reflect.tidy(res.data), "model": res.model}


def _problems_text(r: dict[str, Any]) -> str:
    return (
        "\n".join(
            f"- ({p.get('stage')}{' ' + p['call'] if p.get('call') else ''}) {p.get('what')}"
            for p in r.get("problems") or []
            if isinstance(p, dict)
        )
        or "-"
    )


# ── 다시 돌기 ────────────────────────────────────────────────────────


async def rewrite(got: dict[str, Any], r: dict[str, Any]) -> dict[str, Any]:
    """retry answer: 근거는 그대로, 답 쓰기만 점검이 찾은 문제를 붙여 다시"""
    m = got["_reflect"]
    user = m["writer_input"] + prompt.REFLECT_ANSWER_FIX.format(
        answer=got.get("answer") or "", problems=_problems_text(r), hint=r.get("hint") or ""
    )
    observations = (got.get("trace") or {}).get("agent_tools") or []
    # 숫자 대조는 근거(답 쓰기 입력)로만 — 앞 답 글의 숫자는 허용 글에 넣지 않는다
    answer, model, checks = await integrated._write_checked(  # noqa: SLF001
        user, m["writer_input"], observations
    )
    answer = integrated.with_sources(answer, m["sources"], m["asked"], m["screen"])
    trace = dict(got.get("trace") or {})
    trace["writer"] = {"model": model, "checks": checks, "reflect": "answer"}
    return {**got, "answer": answer, "trace": trace}


def _copy(state: dict[str, Any], n: int) -> dict[str, Any]:
    """세션 사본: 이 턴 앞까지의 기록 · 조회 결과 사본 (다음 턴과 섞이지 않게)"""
    return {
        **state,
        "history": list(state["history"][:n]),
        "refs": dict(state["refs"]),
        "results": dict(state["results"]),
        "regions": set(state["regions"]),
        "combine_seen": set(state["combine_seen"]),
        "drawn": [],
    }


async def rerun(
    sid: str, got: dict[str, Any], r: dict[str, Any], state: dict[str, Any], n: int
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """retry lookup: 조회 담당을 힌트와 함께 처음부터 → (응답, 턴, 사본 세션)"""
    m = got["_reflect"]
    route = m["route"]
    asked = [
        f"- {o.get('id')}: {o.get('input')}"
        for o in (got.get("trace") or {}).get("agent_tools") or []
        if o.get("tool") == "query_statistics"
    ]
    hint = prompt.REFLECT_LOOKUP_HINT.format(
        asked="\n".join(asked) or "(없음)", problems=_problems_text(r), hint=r.get("hint") or ""
    )
    work = _copy(state, n)
    work["context"] = integrated._context(work, route.relation)  # noqa: SLF001
    out, turn = await integrated._answer(  # noqa: SLF001
        sid,
        got["question"],
        route,
        m.get("pick"),
        work,
        m["screen"],
        time.perf_counter(),
        hint=hint,
    )
    out["trace"]["reflect"] = "lookup"
    return out, turn, work


def _apply(sid: str, n: int, turn: dict[str, Any], work: dict[str, Any] | None) -> bool:
    """고친 턴을 세션 기록에. 그 사이 다음 말이 왔으면 건드리지 않는다 (D4)"""
    state = integrated._sessions.get(sid)  # noqa: SLF001
    if state is None or len(state["history"]) != n + 1:
        return False
    state["history"][n] = turn
    if work is not None:
        for key in ("refs", "results", "regions", "combine_seen", "next_id"):
            state[key] = work[key]
    return True


async def review(
    sid: str, got: dict[str, Any], n: int, say: Callable[[str], None] | None = None
) -> dict[str, Any]:
    """점검 → (고칠 것이 있으면) 다시 한 번.
    n: 세션 기록에서 이 턴의 자리. say: 다시 돌기 전에 '앗, …'을 알린다.
    → {"status": same | kept | revised, "check", "note", "out"(revised), "why"(kept), "applied"}"""
    state = integrated._sessions.get(sid)  # noqa: SLF001
    if state is None:
        return {"status": "error", "why": "세션 없음"}
    r = await check(got, state["history"][:n])
    if r["retry"] == "none":
        return {"status": "same", "check": r}
    note = (r.get("user_note") or "").strip() or reflect.DEFAULT_NOTE
    if say:
        say(note)
    work = None
    if r["retry"] == "answer":
        out = await rewrite(got, r)
        turn = (
            {**state["history"][n], "answer": out["answer"]} if n < len(state["history"]) else None
        )
    else:
        out, turn, work = await rerun(sid, got, r, state, n)
    if out.get("status") != "ok" and got.get("status") == "ok":  # 다시 돈 답이 값을 못 냄
        return {
            "status": "kept",
            "check": r,
            "note": note,
            "why": f"다시 계산했지만 값을 내지 못함 ({out.get('status')})",
        }
    applied = turn is not None and _apply(sid, n, turn, work)
    return {"status": "revised", "check": r, "note": note, "out": out, "applied": applied}


# ── 뒤에서 도는 작업 (화면) ────────────────────────────────────────────


def start(
    got: dict[str, Any],
    present: Callable[[dict[str, Any]], dict[str, Any]],
    persist: Callable[[dict[str, Any], str, str], Awaitable[None]] | None = None,
) -> str | None:
    """첫 답 뒤에 점검을 뒤에서 돌린다 → 작업 번호 (점검 대상이 아니면 None).
    present: 고친 통합판 응답 → 화면 답 모양 (integrated_screen.to_screen)
    persist: 고친 화면 답 · 앗 문장 · 처음 답 → 대화 저장 바꾸기 (로그인 턴만)"""
    if not (ENABLED and due(got)):
        return None
    sid = got["session_id"]
    state = integrated._sessions.get(sid)  # noqa: SLF001
    if state is None or not state["history"]:
        return None
    n = len(state["history"]) - 1  # 방금 덧붙인 이 턴
    now = time.monotonic()
    for key in [k for k, v in _jobs.items() if v["at"] + KEEP < now]:
        _jobs.pop(key, None)
    rid = secrets.token_urlsafe(9)
    _jobs[rid] = {"status": "checking", "at": now}
    task = asyncio.create_task(_job(rid, sid, got, n, present, persist))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return rid


async def _job(rid, sid, got, n, present, persist) -> None:
    job = _jobs[rid]
    try:
        res = await review(sid, got, n, say=lambda note: job.update(status="rechecking", note=note))
        if res["status"] in ("same", "error"):
            job.update(status=res["status"], **({"why": res["why"]} if res.get("why") else {}))
            return
        if res["status"] == "kept":
            job.update(status="kept", note=res["note"], why=res["why"])
            return
        answer = await asyncio.to_thread(present, res["out"])
        if persist is not None:
            await persist(answer, res["note"], got.get("answer") or "")
        job.update(status="revised", note=res["note"], answer=answer)
    except Exception as e:  # 점검이 깨져도 첫 답은 이미 나갔다 — 화면에는 '점검 못 함'만
        logger.exception("통합판 자기 점검 실패")
        job.update(status="error", why=type(e).__name__)


def result(rid: str) -> dict[str, Any] | None:
    """화면이 읽는 점검 상태:
    checking · rechecking(note) · same · kept · revised(note, answer) · error"""
    job = _jobs.get(rid)
    return None if job is None else {k: v for k, v in job.items() if k != "at"}
