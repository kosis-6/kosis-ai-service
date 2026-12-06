"""계산 계획 노드와 계획 검사 노드.

plan: LLM이 계획 JSON을 쓴다 (값 목록 · 연산 단계 · 출력). 검사에서 걸렸으면 이유를 보고 다시 쓴다.
check: 코드가 계획을 검사한다 (plan/validate.py). 고쳐 쓰지 않고, 걸리면 plan 으로 되돌린다.
"""

import asyncio
import json
import os
from datetime import date
from functools import cache
from typing import Any

from app.askflow import prompts, table_detail, tables
from app.askflow.llm import chat_json
from app.askflow.plan import period
from app.askflow.plan.ops import OPS, STATS
from app.askflow.plan.validate import validate
from app.askflow.state import AskState

MAX_ATTEMPTS = 3  # 처음 1번 + 다시 쓰기 2번
# 고른 표는 자세한 설명(table_detail: 모든 칸 · 단계 · X 칸 · 표 메모).
# 0이면 예전 짧은 설명 (비교 실험용)
DETAIL = os.environ.get("ASKFLOW_TABLE_DETAIL", "1") != "0"
# 다음 후보 표에도 칸 이름(축마다 30개)을 보여 줄지 — 실험 (12/05 세진). 0이면 짧은 설명
FALLBACK_CELLS = os.environ.get("ASKFLOW_PLAN_FALLBACK_CELLS", "0") != "0"


def _describe(tbl_id: str) -> str | None:
    return table_detail.detail(tbl_id) if DETAIL else tables.describe(tbl_id)


# 출력 틀 (vLLM이 이 틀대로만 쓰게 강제한다 — 여기 없는 칸은 모델이 쓸 수 없다.
# 12/05까지 clarify · assumptions · metrics 가 빠져 있어 약 1,000개 계획에서 한 번도 나오지 않았음)
SCHEMA = {
    "type": "object",
    "properties": {
        "restated": {"type": "string"},
        "shape": {"type": "string"},
        "status": {"type": "string", "enum": ["ready", "clarify"]},
        "clarify": {"type": ["object", "null"]},
        "assumptions": {"type": "array"},
        "metrics": {"type": "array"},
        "values": {"type": "array"},
        "steps": {"type": "array"},
        "output": {"type": "object"},
    },
    "required": [
        "restated",
        "shape",
        "status",
        "clarify",
        "assumptions",
        "values",
        "steps",
        "output",
    ],
}


@cache
def system_prompt() -> str:
    """연산 목록 · 시점 꼴은 코드의 표에서 만들어 넣는다 (프롬프트와 코드가 어긋나지 않게)"""
    ops = "\n".join(
        f"- {name}: 입력 {op.n_in[0]}~{op.n_in[1]}개"
        + (f", 필수 인자 {list(op.required)}" if op.required else "")
        + (f", 선택 인자 {list(op.optional)}" if op.optional else "")
        + (f" — {op.note}" if op.note else "")
        for name, op in OPS.items()
    )
    kinds = "\n".join(
        f'- {{"kind": "{k}"'
        + "".join(f', "{f}": 숫자' for f in fields)
        + "".join(f', "{f}": 숫자(선택)' for f in period.OPTIONAL.get(k, ()))
        + "}"
        + (f" — {period.NOTES[k]}" if k in period.NOTES else "")
        for k, fields in period.KINDS.items()
    )
    kinds += '\n- latest 에만 "grain": "year" (연간 값을 꼭 원할 때. 없으면 월별 최신 우선)'
    text = prompts.load("plan").replace("{ops}", ops).replace("{periods}", kinds)
    if STATS:  # 통계 검정 · 예측 (12/06 실험)
        text += "\n" + prompts.load("plan_stats")
    return text


async def plan(state: AskState) -> dict[str, Any]:
    question = state["route"]["question_full"]
    pick = state["pick"]
    detail = await asyncio.to_thread(_describe, pick["tbl_id"])  # DB 읽기는 루프 밖에서
    parts = [f"질문: {question}", f"\n[고른 표] {pick['tbl_id']}\n{detail}"]
    if pick.get("fallback"):
        if DETAIL:  # 표 두 개가 필요할 때 쓸 수 있게 다음 후보도 설명을 붙인다
            describe = table_detail.compact if FALLBACK_CELLS else tables.brief
            briefs = await asyncio.gather(
                *(asyncio.to_thread(describe, t) for t in pick["fallback"])
            )
            parts += [
                f"\n[다음 후보 표] {t} — {b or '(표 정보 없음)'}"
                for t, b in zip(pick["fallback"], briefs, strict=True)
            ]
        else:
            parts.append("\n[다음 후보 표] " + ", ".join(pick["fallback"]))
    if (state.get("reflection") or {}).get("text"):  # 자기 점검 뒤 다시 (12/06 실험)
        parts.append("\n" + state["reflection"]["text"])
    if state.get("plan_errors"):
        parts.append(
            "\n[앞 계획이 검사에 걸림 — 아래를 고쳐 다시 쓰기]\n"
            + json.dumps(state.get("plan"), ensure_ascii=False)
            + "\n"
            + "\n".join(f"- {e}" for e in state["plan_errors"])
        )
    res = await chat_json(
        system_prompt(), "\n".join(parts), SCHEMA, effort="low", max_tokens=8000, node="plan"
    )
    attempts = state.get("plan_attempts", 0) + 1
    return {
        "plan": res.data,
        "plan_attempts": attempts,
        "notices": [*state.get("notices", []), *res.notices],
        "trace": [
            *state.get("trace", []),
            {"node": "plan", "model": res.model, "attempt": attempts, "out": res.data},
        ],
    }


def check(state: AskState) -> dict[str, Any]:
    pick = state.get("pick") or {}
    allowed = {pick.get("tbl_id"), *(pick.get("fallback") or [])} - {None}
    errors = validate(
        state["plan"], state["route"]["question_full"], date.today(), tables=allowed or None
    )
    return {
        "plan_errors": errors,
        "trace": [*state.get("trace", []), {"node": "check", "errors": errors}],
    }


def next_after_check(state: AskState) -> str:
    if not state["plan_errors"]:
        # 되묻는 계획은 계산하지 않고 끝 (되묻기 답이 오면 갈래 나누기가 이어 받음)
        return "end" if (state.get("plan") or {}).get("status") == "clarify" else "ok"
    return "retry" if state.get("plan_attempts", 0) < MAX_ATTEMPTS else "fail"
