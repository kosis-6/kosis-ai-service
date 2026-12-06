"""갈래 고르기 (통합 실험 exp/integrated-1206, 12/06 구조 바꿈).

대화 계층에 들어가기 전에 한 번 갈래를 고른다:
  chat(인사 · 잡담) · refuse(범위 밖 · 원인 · 전망) · tables(표 안내) ·
  concept(개념 · 정의) · numeric(통계 수치)
앞 대화가 있으면 이어 묻기 관계(new · followup · clarify_reply)도 함께 고른다 — askflow follow.py 의
질문(RELATION_Q · CRITERIA)을 그대로 쓴다.

Jev(결정 모델)가 고르고, Jev 를 못 쓰면(키 없음 · 실패) 같은 질문을 Qwen 이 고른다
(기록에 by 로 남김).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.askflow import follow, jev
from app.askflow.llm import chat_json

logger = logging.getLogger(__name__)

ROUTES = {
    "chat": (
        "Greeting, thanks, small talk, or asking what this chatbot can do. "
        "Not a statistics request."
    ),
    "refuse": (
        "Cannot be answered with statistics values: asks the cause or reason of a trend "
        "('왜 줄었어'), asks a forecast or opinion ('오를까', '좋아질까'), or asks something "
        "outside Korean population statistics (weather, stock prices, house prices, education, "
        "administrative procedures like where to get a document)."
    ),
    "tables": (
        "Asks which statistics tables or data exist or where to find them, not a value "
        "('어떤 통계가 있어', '자료 어디서 봐')."
    ),
    "concept": (
        "Asks the meaning, definition or formula of an indicator or term without asking its "
        "value ('합계출산율이 뭐야', '노령화지수 어떻게 계산해')."
    ),
    "numeric": (
        "Asks a population statistics value, count, ratio, comparison, trend, ranking or "
        "calculation, even if region or period is vague or missing ('우리 동네 출생아 수', "
        "'서울 인구', '외국인 비율 어디가 높아'). Also a follow-up that changes conditions of an "
        "earlier statistics question."
    ),
}
ROUTE_Q = (
    "A Korean population-statistics chatbot receives the new message (the conversation may be "
    "in the state). What kind of request is the new message?"
)
RELATIONS = ("new", "followup", "clarify_reply")


@dataclass
class Route:
    route: str
    relation: str  # new · followup · clarify_reply (앞 대화가 없으면 new)
    by: str  # jev · llm
    trace: dict[str, Any] = field(default_factory=dict)


def state_text(history: list[dict[str, Any]], question: str) -> str:
    """앞 대화를 Jev · LLM 이 읽을 글로 (askflow follow.history_text 와 같은 모양, 12/06).

    사용자 말만이 아니라 그 턴에 엔진에 넘긴 질문 · 보여 준 값 · 쓴 표를 함께 준다 — "0~12세는?"
    처럼 짧은 말이 앞 턴을 잇는지 판단할 재료. 고르거나 지우지 않고 모양만 바꾼다."""
    lines = []
    for k, t in enumerate(history[-follow.MAX_TURNS :], 1):
        lines.append(f"[turn {k}] user said: {t['user']}")
        if t.get("asked"):
            lines.append(f'[the chatbot asked the user]: "{t["answer"][:300]}"')
            continue
        for ev in t.get("evidence") or []:
            lines.append(f"         question used: {ev.get('restated') or ev.get('input')}")
            lines.append(f"         result: {ev.get('status')}")
            if ev.get("values"):
                lines.append(
                    "         values shown (chosen by the system, not said by the user): "
                    + "; ".join(ev["values"])
                )
            if ev.get("tables"):
                lines.append(f"         tables: {', '.join(ev['tables'])}")
        lines.append(f"         chatbot answered: {t['answer'][:200]}")
    conv = "\n".join(lines)
    return f"<conversation>\n{conv}\n</conversation>\nnew message: {question}"


def _questions(history: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    qs: dict[str, dict[str, Any]] = {"route": {"instructions": ROUTE_Q, "criteria": ROUTES}}
    if history:
        last_asked = bool(history[-1].get("asked"))
        criteria = {k: follow.CRITERIA[k] for k in RELATIONS if last_asked or k != "clarify_reply"}
        qs["relation"] = {"instructions": follow.RELATION_Q, "criteria": criteria}
    return qs


async def choose(question: str, history: list[dict[str, Any]]) -> Route:
    state = state_text(history, question)
    qs = _questions(history)
    try:
        got, model = await jev.choose(state, qs)
        rel = got.get("relation")
        return Route(
            got["route"].choice,
            rel.choice if rel else "new",
            "jev",
            {
                "model": model,
                "route": got["route"].choice,
                "confidence": got["route"].confidence,
                **({"relation": rel.choice, "relation_confidence": rel.confidence} if rel else {}),
            },
        )
    except jev.JevUnavailable as e:
        logger.info("Jev 못 씀 → Qwen 이 갈래를 고름: %s", e)
        return await _by_llm(state, qs, str(e))


async def _by_llm(state: str, qs: dict[str, dict[str, Any]], why: str) -> Route:
    """Jev 와 같은 질문 · 같은 선택지를 LLM 에 묻는다 (고르기만, 다시 쓰기 없음)"""
    parts, props = [], {}
    for qid, q in qs.items():
        opts = "\n".join(f"  - {k}: {v}" for k, v in q["criteria"].items())
        parts.append(f"[{qid}] {q['instructions']}\n{opts}")
        props[qid] = {"type": "string", "enum": list(q["criteria"])}
    system = (
        "Answer each question by choosing exactly one option id. Output JSON only.\n\n"
        + "\n\n".join(parts)
    )
    schema = {"type": "object", "properties": props, "required": list(props)}
    res = await chat_json(system, state, schema, effort="off", max_tokens=200)
    return Route(
        res.data["route"],
        res.data.get("relation") or "new",
        "llm",
        {"model": res.model, "jev_error": why, **res.data},
    )
