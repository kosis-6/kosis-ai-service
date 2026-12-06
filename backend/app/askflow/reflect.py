"""답 뒤 자기 점검 (12/06 밤 실험, 세진 지시). ASKFLOW_REFLECT=1 일 때 respond 쪽에서 부른다.

흐름 (사용자가 빈 화면으로 기다리지 않게):
  1. 그래프를 한 번 돌려 첫 답을 **바로 보여 준다** (stream 의 첫 사건 "answer")
  2. 점검 LLM(Qwen)이 질문 · 고른 표 · 계획 · 고른 칸 · 계산 결과 · 답을 함께 보고
     질문에 맞게 답했는지 본다
  3. 문제가 있으면 "앗, …" 한 문장(사건 "reflect")을 보여 주고, 문제와 힌트를 붙여 그래프를
     다시 돈다 (표부터 · 계획부터는 점검 결과에 따라 — 다시 도는 표 고르기 · 계획 LLM 이 판단)
  4. 두 번째 답(사건 "answer", revised=true). 다시 돈 답이 값을 못 내면 첫 답을 그대로 두고
     그렇게 알린다.

원칙 (세진 12/05~06): 판단은 LLM, 코드는 모양 검사만. 점검은 한 번만(시간 · 비용).
점검 LLM 은 숫자를 새로 만들지 않는다 — 다시 계산은 그래프(코드)가 한다.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date
from typing import Any

from app.askflow import graph, prompts, tables
from app.askflow.llm import chat_json
from app.askflow.nodes import answer_guard as guard
from app.askflow.nodes.answer import facts_text
from app.askflow.state import AskState

ENABLED = os.environ.get("ASKFLOW_REFLECT", "0") == "1"
DEFAULT_NOTE = "앗, 다시 확인해 보니 놓친 부분이 있어요. 다시 계산해 볼게요."
CHECKED = ("answered", "failed")  # 되묻기 · 거절 · 표 안내는 점검하지 않음
SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["ok", "wrong", "unsure"]},
        "problems": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "stage": {"type": "string", "enum": ["table", "plan", "cells", "answer"]},
                    "what": {"type": "string"},
                },
                "required": ["stage", "what"],
            },
        },
        "retry": {"type": "string", "enum": ["none", "pick", "plan"]},
        "hint": {"type": "string"},
        "user_note": {"type": "string"},
    },
    "required": ["verdict", "problems", "retry", "hint", "user_note"],
}


def evidence(state: AskState) -> str:
    """점검 LLM 에 줄 것: 질문 → 표 → 계획(값 · 단계 · 가정) → 고른 칸 → 결과 → 답"""
    out = [
        f"[오늘] {date.today().isoformat()}",
        f"[질문] {(state.get('route') or {}).get('question_full') or state.get('question')}",
        *engine_lines(state),
    ]
    ans = state.get("answer") or {}
    out.append(f"\n[답 (상태 {ans.get('status')})]\n{ans.get('text') or ''}")
    if ans.get("notes"):
        out.append("[답의 주의] " + " / ".join(ans["notes"]))
    return "\n".join(out)


def engine_lines(state: AskState) -> list[str]:
    """그래프 상태 하나의 표 · 계획 · 칸 · 결과 (통합판 점검도 엔진 결과마다 쓴다)"""
    pick = state.get("pick") or {}
    plan = state.get("plan") or {}
    tbl = pick.get("tbl_id")
    name = ((tables.meta(tbl) or {}).get("name") if tbl else None) or "-"
    out: list[str] = []
    out.append(f"[고른 표] {tbl} 「{name}」 — 고른 이유: {pick.get('why') or '-'}")
    vals = [
        {k: v.get(k) for k in ("id", "measure", "unit_kind", "region", "period", "breakdown")}
        for v in plan.get("values") or []
        if isinstance(v, dict)
    ]
    out.append("[계획의 값] " + json.dumps(vals, ensure_ascii=False))
    steps = [
        {k: s.get(k) for k in ("id", "op", "in", "args")}
        for s in plan.get("steps") or []
        if isinstance(s, dict)
    ]
    out.append("[계획의 계산 단계] " + json.dumps(steps, ensure_ascii=False))
    cells = (state.get("cells") or {}).get("found") or {}
    for vid, c in cells.items():
        out.append(f"[고른 칸 {vid}] 표 {c.get('table')} — {c.get('why') or ''}")
    if (state.get("cells") or {}).get("missing"):
        out.append(f"[칸을 못 찾은 값] {state['cells']['missing']}")
    if state.get("plan_errors"):
        out.append(f"[계획 검사에 끝까지 걸린 것] {state['plan_errors'][:4]}")
    out.append("\n" + facts_text(state))
    return out


async def check(state: AskState) -> dict[str, Any]:
    res = await chat_json(
        prompts.load("reflect"), await asyncio.to_thread(evidence, state), SCHEMA, effort="low"
    )
    return {**tidy(res.data), "model": res.model}


def tidy(d: dict[str, Any]) -> dict[str, Any]:
    """점검 LLM 출력의 모양 검사 (통합판 점검도 같이 쓴다)"""
    # 모양 검사만: 문제가 없다는데 다시 하라거나, 다시 하라는데 힌트가 없으면 다시 하지 않는다
    if d.get("verdict") != "wrong" or not (d.get("hint") or "").strip():
        d["retry"] = "none"
    # 사용자에게 보일 한 문장은 답 문장과 같은 언어 검사 — 걸리면 고치지 않고 정해진 문장으로
    # (12/06 1단계: Qwen 이 '它所' · '来的' 같은 중국어를 섞은 문장 3건)
    note = d.get("user_note") or ""
    if note and (guard.foreign_problem(note) or guard.DIGIT.search(note)):
        d["user_note_raw"], d["user_note"] = note, DEFAULT_NOTE
    return d


def hint_text(reflection: dict[str, Any]) -> str:
    """다시 도는 표 고르기 · 계획 LLM 에 붙일 글"""
    probs = "\n".join(
        f"- ({p.get('stage')}) {p.get('what')}" for p in reflection.get("problems") or []
    )
    prev = reflection.get("prev") or {}
    lines = ["[앞 시도의 자기 점검 — 같은 실수를 하지 않게]"]
    if prev.get("tbl_id"):
        lines.append(f"앞에서 고른 표: {prev['tbl_id']}")
    if probs:
        lines.append("점검에서 찾은 문제:\n" + probs)
    lines.append(f"고칠 방향: {reflection.get('hint')}")
    if reflection.get("retry") == "pick":
        lines.append("표 선택부터 다시 본다. 앞 표가 질문에 맞지 않았다면 다른 후보를 고른다.")
    return "\n".join(lines)


async def stream(question: str, pending: dict | None = None) -> AsyncIterator[dict[str, Any]]:
    """사건을 차례로 낸다: answer(첫 답) → [reflect(앗 …) → answer(고친 답)] → done.
    화면은 첫 answer 를 바로 그리고, reflect 가 오면 그 아래에 안내와 '다시 확인 중'을 띄운다."""
    first = await graph.run(question, pending)
    yield {"type": "answer", "round": 1, "state": first}
    status = (first.get("answer") or {}).get("status")
    if status not in CHECKED:
        yield {"type": "done", "reflected": False}
        return
    r = await check(first)
    yield {"type": "check", "result": r}
    if r["retry"] == "none":
        yield {"type": "done", "reflected": False}
        return
    note = (r.get("user_note") or "").strip() or DEFAULT_NOTE
    yield {"type": "reflect", "note": note, "problems": r.get("problems")}
    r["prev"] = {"tbl_id": (first.get("pick") or {}).get("tbl_id"), "plan": first.get("plan")}
    second = await graph.run(question, pending, reflection={**r, "text": hint_text(r)})
    s2 = (second.get("answer") or {}).get("status")
    if s2 != "answered" and status == "answered":  # 다시 돈 답이 값을 못 냄 → 첫 답 유지
        yield {"type": "keep_first", "why": f"다시 계산했지만 값을 내지 못함 ({s2})"}
    else:
        yield {"type": "answer", "round": 2, "revised": True, "state": second}
    yield {"type": "done", "reflected": True}


async def revise(
    state: AskState,
    rerun: Callable[[dict[str, Any]], Awaitable[AskState]],
    say: Callable[[str], None] | None = None,
) -> tuple[AskState, dict[str, Any] | None]:
    """화면 경로(/ask)용 한 줄 연결 (12/07): 이미 낸 상태를 점검하고,
    고쳐야 하면 rerun(reflection) 으로 다시 돈다.
    say 는 진행 안내(예: progress.now)로 '답 점검' · '앗, …'을 화면에 띄운다.
    돌려주는 것: (최종 상태, 고쳤으면 {"note", "first_text", "problems", "kept_first"} 아니면 None).
    다시 돈 답이 값을 못 내면 첫 상태를 그대로 돌려주고 kept_first=True."""
    status = (state.get("answer") or {}).get("status")
    if status not in CHECKED:
        return state, None
    if say:
        say("답 점검")
    r = await check(state)
    if r["retry"] == "none":
        return state, None
    note = (r.get("user_note") or "").strip() or DEFAULT_NOTE
    if say:
        say(note)
    r["prev"] = {"tbl_id": (state.get("pick") or {}).get("tbl_id"), "plan": state.get("plan")}
    second = await rerun({**r, "text": hint_text(r)})
    info = {
        "note": note,
        "first_text": (state.get("answer") or {}).get("text"),
        "problems": r.get("problems") or [],
        "kept_first": False,
    }
    s2 = (second.get("answer") or {}).get("status")
    if s2 != "answered" and status == "answered":
        return state, {**info, "kept_first": True}
    return second, info


async def run(question: str, pending: dict | None = None) -> dict[str, Any]:
    """stream 을 끝까지 모아 (첫 답, 점검, 최종 답) 으로 — 측정 · 시험용"""
    out: dict[str, Any] = {"events": []}
    async for ev in stream(question, pending):
        out["events"].append(ev["type"])
        if ev["type"] == "answer":
            out["first" if ev["round"] == 1 else "second"] = ev["state"]
        elif ev["type"] == "check":
            out["check"] = ev["result"]
        elif ev["type"] == "reflect":
            out["note"] = ev["note"]
    out["final"] = out.get("second") or out.get("first")
    return out
