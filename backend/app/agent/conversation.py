"""대화 계층(Main Agent) 실험. exp/conversation-agent-1205.

기존 통계 파이프라인(ask_session.handle)을 고치지 않고 도구로 감싼다. LLM 은 사용자의 말을 이해하고
도구를 고르고 답을 쓴다. 수치는 도구 결과에서만 나오고, 답의 숫자는 코드가 도구 결과와 대조한다.

기존 경로와 나란히 비교하기 위한 실험 코드이며, API 경로에는 연결하지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import date
from typing import Any
from uuid import uuid4

from app.agent import chart_tool
from app.prompts import conversation as prompt
from app.services.llm import llm_calls, llm_json, search_llm

logger = logging.getLogger(__name__)

MODEL = "HCX-007"
MAX_STEPS = 4
MAX_CALLS = 6
TOOL_CONCURRENCY = 3
HISTORY_TURNS = 6
ANSWER_CHARS = 500
MAX_TOKENS = 1200
SESSIONS_MAX = 512
RESULTS_KEPT = 24

_sessions: dict[str, dict[str, Any]] = {}

NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
FREE_AFTER = re.compile(r"^\s*(년|세|살|개|가지|번|위|단계|월|일|분기|차|명당|배)")


# ── 세션 ──────────────────────────────────────────────────────────────


def _session(session_id: str | None) -> tuple[str, dict[str, Any]]:
    if session_id and session_id in _sessions:
        return session_id, _sessions[session_id]
    sid = session_id or f"C_{uuid4().hex[:12]}"
    if len(_sessions) >= SESSIONS_MAX:
        _sessions.pop(next(iter(_sessions)))
    _sessions[sid] = {"history": [], "pipe_sid": None, "results": {}, "next_id": 0}
    return sid, _sessions[sid]


def _history_text(state: dict[str, Any]) -> str:
    lines = []
    for turn in state["history"][-HISTORY_TURNS:]:
        lines.append(f"사용자: {turn['user']}")
        for ev in turn.get("evidence") or []:
            lines.append(f"  (조회 {ev['id']}: {json.dumps(ev, ensure_ascii=False)})")
        lines.append(f"챗봇: {turn['answer'][:ANSWER_CHARS]}")
    return "\n".join(lines) or "(첫 질문)"


# ── 도구 ──────────────────────────────────────────────────────────────


def _compact(sid: str, question: str, res: dict[str, Any]) -> dict[str, Any]:
    """LLM 에 보여 줄 통계 결과 요약. 숫자는 파이프라인 답과 결과에서만 가져온다."""
    result = res.get("result") if isinstance(res.get("result"), dict) else {}
    sources = res.get("sources") or []
    if isinstance(sources, dict):
        sources = [sources]
    out = {
        "id": sid,
        "input": question,
        "status": res.get("status"),
        "answer": (res.get("answer") or "")[:ANSWER_CHARS],
    }
    for key in ("indicator", "region", "year", "value", "unit", "sex"):
        if result.get(key) not in (None, "", []):
            out[key] = result[key]
    names = [s.get("name") for s in sources if isinstance(s, dict) and s.get("name")]
    if names:
        out["source"] = names[:3]
    out["chartable"] = bool(res.get("chart"))
    return out


def _label(res: dict[str, Any]) -> str:
    result = res.get("result") if isinstance(res.get("result"), dict) else {}
    parts = [result.get(k) for k in ("region", "indicator")]
    return " ".join(str(p) for p in parts if isinstance(p, str) and p)


def _keep_result(state: dict[str, Any], rid: str, res: dict[str, Any]) -> None:
    """조회 결과를 대화 상태에 남긴다: 다음 턴에도 make_chart 가 id 로 다시 그린다."""
    kept = state["results"]
    kept[rid] = {"chart": res.get("chart"), "result": res.get("result"), "label": _label(res)}
    while len(kept) > RESULTS_KEPT:
        kept.pop(next(iter(kept)))


async def _query_statistics(question: str, user_id: int | None) -> dict[str, Any]:
    from app.services.ask import ask_session

    return await ask_session.handle(None, question, user_id, listed=False)


async def _reuse_last_result(
    request: str, state: dict[str, Any], user_id: int | None
) -> dict[str, Any]:
    from app.services.ask import ask_session

    if not state.get("pipe_sid"):
        return {"status": "no_previous", "answer": "앞에서 조회한 통계 결과가 없습니다."}
    return await ask_session.handle(state["pipe_sid"], request, user_id, listed=False)


def _matches(key: str, name: str) -> bool:
    name = re.sub(r"\s+", "", name)
    return bool(key) and (key in name or name in key)


def _definitions(term: str) -> list[dict[str, Any]]:
    """지표 정의 · 산출식 찾기: 코드의 INDICATORS 와 지표 사전(mart.indicator_dict)."""
    from app.core.stats_db import rows
    from app.services.statistics import indicators

    key = re.sub(r"\s+", "", term)
    found: dict[str, dict[str, Any]] = {}
    for name, spec in indicators.INDICATORS.items():
        if _matches(key, name):
            found[name] = {
                "name": name,
                **{
                    k: spec[k]
                    for k in ("formula", "unit", "meaning")
                    if isinstance(spec.get(k), str)
                },
                "operands": [o[1] for o in spec.get("operands") or []],
            }
    try:
        dict_rows = rows("select name, unit, method, aliases, note from mart.indicator_dict")
    except Exception:  # 실험: 사전을 못 읽어도 코드 정의로 답한다
        logger.exception("지표 사전 읽기 실패")
        dict_rows = []
    for row in dict_rows:
        names = [row["name"], *json.loads(row.get("aliases") or "[]")]
        if any(_matches(key, n) for n in names):
            entry = found.setdefault(row["name"], {"name": row["name"]})
            entry.setdefault("unit", row.get("unit"))
            if row.get("note"):
                entry["note"] = row["note"]
            entry["aliases"] = names[1:6]
    if found:
        for entry in found.values():
            entry["basis"] = indicators.POP_BASIS
    return list(found.values())[:4]


async def _run_tool(
    call: dict[str, Any], tool_id: str, state: dict[str, Any], user_id: int | None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """도구 하나 실행. (LLM 에 보여 줄 관찰, 파이프라인 전체 응답) 을 돌려준다."""
    tool, text = call.get("tool"), (call.get("input") or "").strip()
    if not text:
        return {"id": tool_id, "tool": tool, "error": "input 이 비었습니다"}, None
    try:
        if tool == "query_statistics":
            res = await _query_statistics(text, user_id)
            return {"tool": tool, **_compact(tool_id, text, res)}, res
        if tool == "reuse_last_result":
            res = await _reuse_last_result(text, state, user_id)
            return {"tool": tool, **_compact(tool_id, text, res)}, res
        if tool == "lookup_definition":
            defs = await asyncio.to_thread(_definitions, text)
            return {"id": tool_id, "tool": tool, "input": text, "found": defs}, None
    except Exception as e:  # 실험: 한 도구가 실패해도 다른 요청은 답한다
        logger.exception("도구 실패: %s", tool)
        return {"id": tool_id, "tool": tool, "input": text, "error": f"{type(e).__name__}"}, None
    return {"id": tool_id, "tool": tool, "error": "모르는 도구"}, None


# ── LLM ───────────────────────────────────────────────────────────────


async def _decide(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    def request(llm: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return messages, search_llm.json_options(prompt.SCHEMA, MAX_TOKENS)

    with llm_calls.stage("conversation_agent"):
        result, _ = await search_llm.ask(MODEL, request)
    return llm_json.loads(result.content)[0]


# ── 숫자 대조 ─────────────────────────────────────────────────────────


def _numbers_in(text: str) -> set[str]:
    return {m.group().replace(",", "") for m in NUMBER.finditer(text or "")}


def unsupported_numbers(answer: str, allowed_text: str) -> list[str]:
    """답에 있는데 근거(도구 결과 · 앞 대화 · 질문)에 없는 숫자.

    연도 · 나이 · 개수처럼 쓰인 숫자는 뺀다.
    """
    allowed = _numbers_in(allowed_text)
    bad = []
    for m in NUMBER.finditer(answer or ""):
        raw = m.group().replace(",", "")
        if raw in allowed or FREE_AFTER.match(answer[m.end() :]):
            continue
        if raw.isdigit() and int(raw) < 10:
            continue
        if "." in raw and raw.rstrip("0").rstrip(".") in allowed:
            continue
        bad.append(m.group())
    return bad


# ── 한 턴 ─────────────────────────────────────────────────────────────


async def handle(
    session_id: str | None, question: str, user_id: int | None = None
) -> dict[str, Any]:
    """대화 계층으로 한 턴을 처리한다. 응답 모양은 ask_session.handle 과 맞춘다(채점기 재사용)."""
    start = time.perf_counter()
    sid, state = _session(session_id)
    calls = llm_calls.start()
    messages = [
        {"role": "system", "content": prompt.SYSTEM},
        {
            "role": "user",
            "content": f"## 오늘\n{date.today():%Y-%m-%d}\n\n"
            f"## 앞 대화\n{_history_text(state)}\n\n## 지금 사용자 말\n{question}",
        },
    ]
    observations: list[dict[str, Any]] = []
    pipeline: dict[str, dict[str, Any]] = {}
    steps: list[dict[str, Any]] = []
    gate = asyncio.Semaphore(TOOL_CONCURRENCY)
    decision: dict[str, Any] | None = None
    number_retry = False
    used = 0
    drawn_charts: list[dict[str, Any]] = []

    async def limited(call: dict[str, Any], tool_id: str):
        async with gate:
            return await _run_tool(call, tool_id, state, user_id)

    for step in range(MAX_STEPS + 1):
        if step == MAX_STEPS:
            messages.append({"role": "user", "content": prompt.LAST_STEP})
        decision = await _decide(messages)
        if decision is None:
            steps.append({"step": step, "error": "JSON 아님"})
            break
        steps.append({"step": step, **{k: decision.get(k) for k in ("thought", "action", "calls")}})
        messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})
        wants_call = decision.get("action") == "call" and decision.get("calls")
        if wants_call and step < MAX_STEPS and used < MAX_CALLS:
            batch = decision["calls"][: MAX_CALLS - used]
            used += len(batch)
            lookups = [c for c in batch if c.get("tool") != "make_chart"]
            drawings = [c for c in batch if c.get("tool") == "make_chart"]
            ids = []
            for call in lookups:
                state["next_id"] += 1
                prefix = "D" if call.get("tool") == "lookup_definition" else "S"
                ids.append(f"{prefix}{state['next_id']}")
            # 도구마다 별도 task: 파이프라인의 llm_calls 기록이 대화 계층 기록과 섞이지 않는다
            outs = await asyncio.gather(
                *(asyncio.create_task(limited(c, i)) for c, i in zip(lookups, ids, strict=True))
            )
            for (obs, res), tool_id in zip(outs, ids, strict=True):
                observations.append(obs)
                if res is not None:
                    pipeline[tool_id] = res
                    _keep_result(state, tool_id, res)
                    if res.get("session_id") and res.get("status") not in (None, "error"):
                        state["pipe_sid"] = res["session_id"]
            # 차트는 같은 묶음의 조회가 끝난 뒤 그린다 (방금 조회한 id 도 쓸 수 있게)
            for call in drawings:
                drawn, obs = chart_tool.make_chart(call, state["results"])
                if drawn:
                    drawn_charts[:] = drawn
                observations.append({"tool": "make_chart", "sources": call.get("sources"), **obs})
            messages.append(
                {
                    "role": "user",
                    "content": "## 도구 결과\n"
                    + json.dumps(observations[-len(batch) :], ensure_ascii=False, default=str),
                }
            )
            continue
        if decision.get("action") == "call":
            messages.append({"role": "user", "content": prompt.LAST_STEP})
            continue
        evidence_text = " ".join(
            [
                question,
                _history_text(state),
                json.dumps(observations, ensure_ascii=False, default=str),
                *(r.get("answer") or "" for r in pipeline.values()),
                json.dumps(
                    [r.get("result") for r in pipeline.values()], ensure_ascii=False, default=str
                ),
            ]
        )
        bad = unsupported_numbers(decision.get("answer") or "", evidence_text)
        if bad and not number_retry:
            number_retry = True
            steps.append({"step": step, "unsupported_numbers": bad})
            messages.append(
                {"role": "user", "content": prompt.NUMBER_FIX.format(numbers=", ".join(bad))}
            )
            continue
        if bad:
            steps.append({"step": step, "unsupported_numbers": bad, "fallback": True})
            decision = {"answer": "", "use_result": ""}
        break

    res = _with_required(_respond(question, decision or {}, pipeline, observations))
    # 엔진이 자동으로 붙인 차트는 쓰지 않는다: 그릴지 · 어떻게 그릴지는 make_chart 로 정한다
    res["chart"] = drawn_charts[0] if drawn_charts else None
    res["charts"] = drawn_charts if len(drawn_charts) > 1 else None
    state["history"].append(
        {
            "user": question,
            "answer": res["answer"],
            "evidence": [
                {k: v for k, v in o.items() if k != "answer"}
                for o in observations
                if o.get("tool") not in ("lookup_definition", "make_chart")
            ],
        }
    )
    tool_calls = sum(len((r.get("trace") or {}).get("llm_calls") or []) for r in pipeline.values())
    res["session_id"] = sid
    res["question"] = question
    res["trace"] = {
        **(res.get("trace") or {}),
        "agent": steps,
        "agent_tools": observations,
        "llm_calls": list(calls),
        "llm_calls_total": len(calls) + tool_calls,
        "agent_ms": round((time.perf_counter() - start) * 1000),
    }
    return res


def _sources_line(pipeline: dict[str, dict[str, Any]]) -> str:
    seen, lines = set(), []
    for res in pipeline.values():
        if res.get("status") != "ok":
            continue
        sources = res.get("sources") or []
        if isinstance(sources, dict):
            sources = [sources]
        for s in sources:
            if isinstance(s, dict) and s.get("name") and s["name"] not in seen:
                seen.add(s["name"])
                lines.append(f"출처: {s['name']}")
    return "\n".join(lines)


def _respond(
    question: str,
    decision: dict[str, Any],
    pipeline: dict[str, dict[str, Any]],
    observations: list[dict[str, Any]],
) -> dict[str, Any]:
    """최종 응답. 그대로 보여 줄 결과가 있으면 파이프라인 응답을 바탕으로, 아니면 대화 응답으로."""
    text = (decision.get("answer") or "").strip()
    chosen = pipeline.get((decision.get("use_result") or "").strip())
    stats = [r for r in pipeline.values()]
    if chosen is not None:
        # LLM 이 쓴 말이 있으면 그것을 요지(첫 문단)로, 엔진 답에서는 요지 뒤의
        # 계산식 · 주의 문구만 잇는다.
        # 화면은 첫 문단을 말풍선에, 나머지를 '수치와 계산식'에 보여 준다.
        res = dict(chosen)
        engine = chosen.get("answer") or ""
        if text:
            detail = engine.split("\n\n", 1)[1] if "\n\n" in engine else ""
            lead = re.sub(r"\n{2,}", "\n", text)
            engine = "\n\n".join(p for p in (lead, detail) if p)
        res["answer"] = engine
        return res
    if not text:
        # LLM 이 답을 못 썼거나 숫자 대조에 두 번 걸림: 파이프라인 답을 이어 붙인다
        parts = [r.get("answer") or "" for r in stats]
        text = "\n\n".join(p for p in parts if p) or "죄송합니다. 이 질문은 지금 답하지 못했습니다."
        sources = ""
    else:
        sources = _sources_line(pipeline)
    base = dict(stats[-1]) if len(stats) == 1 else {"status": "chat" if not stats else "ok"}
    base["answer"] = "\n\n".join(p for p in (text, sources) if p)
    if len(stats) > 1:
        base["results"] = [r.get("result") for r in stats]
        base["sources"] = [s for r in stats for s in (r.get("sources") or [])]
    base.setdefault("request_type", "agent")
    base["full_answer"] = True  # 대화 계층이 쓴 답: 문단을 나누지 않고 말풍선에 모두 보여 준다
    return base


def _with_required(res: dict[str, Any]) -> dict[str, Any]:
    """AskResponse 필수 필드 채우기 (일상 대화 · 여러 조회를 합친 답에는 없다)."""
    for key, empty in (("parsed", {}), ("result", {}), ("sources", [])):
        if res.get(key) is None:
            res[key] = empty
    return res
