"""표 고르기 노드: 검색 후보 중 질문에 답할 표 하나를 LLM이 고른다.

후보 = 기존 순위 10개 + 임베딩 후보(S1, 최대 20개).

고른 표가 없으면(none) 범위 밖으로 본다 — 실험실(12/04): DB에 없는 통계 주제 16/18을 여기서 거름.
고른 표 외 상위 후보 5개는 fallback 으로 넘긴다 (항목 고르기가 고른 표에서 못 찾으면 동시에 시도).
실험실 시험: 실질 정확도 82.7%(엄격) · 94.2%(느슨) (table_pick_test.py, 조건 D).
"""

import asyncio
from typing import Any

from app.askflow import prompts, tables
from app.askflow.llm import chat_json
from app.askflow.state import AskState

TOP_K = 20  # 검색이 넘긴 후보 전부 (기본 10, S1을 켜면 최대 20)
FALLBACK = 5
SCHEMA = {
    "type": "object",
    "properties": {"pick": {"type": "string"}, "why": {"type": "string"}},
    "required": ["pick", "why"],
}


async def pick(state: AskState) -> dict[str, Any]:
    question = state["route"]["question_full"]
    cands = [c["tbl_id"] for c in state["search"]["candidates"][:TOP_K]]
    # 이어 묻기 턴: 앞 턴이 쓴 표가 후보에 없으면 덧붙여 LLM 이 볼 수 있게 한다 (고르기는 LLM)
    prev = [p for p in ((state.get("context") or {}).get("prev_tables") or []) if p.get("tbl_id")]
    cands += [p["tbl_id"] for p in prev if p["tbl_id"] not in cands]
    if not cands:  # 검색이 아무것도 못 찾음 → LLM을 부르지 않고 '맞는 표 없음'
        out = {"tbl_id": None, "why": "검색 후보 없음", "fallback": [], "raw": None}
        return {"pick": out, "trace": [*state.get("trace", []), {"node": "pick", "out": out}]}
    # 표 설명은 DB를 읽으므로 이벤트 루프 밖(스레드)에서 동시에
    descs = await asyncio.gather(*(asyncio.to_thread(tables.describe, t) for t in cands))
    blocks = [
        f"[후보 {i}] {t}\n{d or '(표 정보 없음)'}"
        for i, (t, d) in enumerate(zip(cands, descs, strict=True), 1)
    ]
    res = await chat_json(
        prompts.load("pick"),
        f"질문: {question}\n{_prev_text(prev, cands)}{_reflection(state)}\n" + "\n\n".join(blocks),
        SCHEMA,
    )
    chosen = _chosen(res.data.get("pick"), cands)
    out = {
        "tbl_id": chosen,
        "why": res.data.get("why", ""),
        "fallback": [t for t in cands if t != chosen][:FALLBACK],
        "raw": res.data.get("pick"),
    }
    return {
        "pick": out,
        "notices": [*state.get("notices", []), *res.notices],
        "trace": [*state.get("trace", []), {"node": "pick", "model": res.model, "out": out}],
    }


def _prev_text(prev: list[dict], cands: list[str]) -> str:
    """앞 대화에서 쓴 표를 후보 번호로 알려 준다 (없으면 빈 문자열)"""
    lines = [
        f"앞 대화에서 쓴 표: 후보 {cands.index(p['tbl_id']) + 1} "
        f"(그때 질문: {p.get('asked') or '-'})"
        for p in prev
        if p["tbl_id"] in cands
    ]
    return "\n".join(lines) + "\n" if lines else ""


def _reflection(state: AskState) -> str:
    """자기 점검 뒤 다시 고를 때: 앞 시도의 문제 · 고칠 방향 (12/06 실험, 고르기는 LLM)"""
    r = state.get("reflection") or {}
    return f"{r['text']}\n" if r.get("text") else ""


def _chosen(raw: Any, cands: list[str]) -> str | None:
    """'3' · '후보 3' · '[3]' → 3번째 후보. none · 범위 밖 번호 · 읽을 수 없음 → None"""
    text = str(raw or "").strip().lower()
    digits = "".join(ch for ch in text if ch.isdigit())
    if text == "none" or not digits:
        return None
    n = int(digits)
    return cands[n - 1] if 1 <= n <= len(cands) else None


def next_after_pick(state: AskState) -> str:
    if state["route"]["route"] == "table_guide":
        return "end"  # 표 안내: 고른 표 + 후보를 안내 (답 쓰기 노드가 생기면 그쪽으로)
    return "plan" if state["pick"]["tbl_id"] else "end"  # 맞는 표 없음 → 범위 밖 답
