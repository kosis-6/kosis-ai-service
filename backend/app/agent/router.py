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
from app.askflow.plan.ops import STATS

logger = logging.getLogger(__name__)

ROUTES = {
    "chat": (
        "Greeting, thanks, small talk, asking what this chatbot can do, or asking about "
        "the team or people who made this chatbot. Not a statistics request."
    ),
    "refuse": (
        "Cannot be answered with statistics values: asks why a trend happened "
        "('왜 줄었어', '무엇 때문이야'), asks a forecast or opinion ('오를까', '좋아질까'), "
        "or asks something that is not a statistic at all (weather, stock prices, "
        "administrative procedures like where to get a document). Do not refuse because of the "
        "subject: whether a table exists is decided later by searching the tables (12/07). "
        "Do not refuse a request to draw or show statistics values as a graph."
    ),
    "tables": (
        "Asks which statistics tables or data exist or where to find them, not a value "
        "('어떤 통계가 있어', '자료 어디서 봐'). Not when the message picks one of the ways the "
        "chatbot just offered to see a value ('실제 값 보기 — [table name]', '공식 추계 보기 — …',"
        " '직접 계산하기 — …') — that wants the values, so it is numeric."
    ),
    "concept": (
        "Asks the meaning, definition or formula of an indicator or term without asking its "
        "value ('합계출산율이 뭐야', '노령화지수 어떻게 계산해')."
    ),
    "numeric": (
        "Asks a statistics value (population, households, housing, education, commuting, "
        "pets or any other subject official tables may hold), count, ratio, comparison, trend, "
        "ranking or "
        "calculation, even if region or period is vague or missing ('우리 동네 출생아 수', "
        "'서울 인구', '외국인 비율 어디가 높아'). Also a follow-up that changes conditions of an "
        "earlier statistics question. Also compares how much factors contributed to a change "
        "('출생보다 사망이 인구 변화에 더 영향을 줬어?', '전입과 출생 중 어느 쪽이 더 컸어?') — "
        "answered by computing each factor's change, so it is not a cause question. "
        "Also asks to draw, redraw or change a graph, chart or table of statistics values, "
        "including values shown earlier in the conversation ('그래프도 그려줘', '막대로 보여줘', "
        "'셋 다 그래프로', '왜 10대만 그렸어? 다시 그려줘') — later steps draw them."
    ),
}
if STATS:  # 검정 · 예측 (ASKFLOW_STATS, askflow route_stats.md 와 같은 뜻, 12/07 세진)
    ROUTES["refuse"] = (
        "Cannot be answered with statistics values: asks why a trend happened "
        "('왜 줄었어', '무엇 때문이야'), asks an opinion or judgement ('좋아질까', '살기 좋아?'), "
        "or asks something that is not a statistic at all (weather, stock prices, "
        "administrative procedures like where to get a document). Do not refuse because of the "
        "subject: whether a table exists is decided later by searching the tables (12/07). "
        "Do not refuse a request to draw or show statistics values as a graph."
    )
    ROUTES["numeric"] += (
        " Also asks a future value ('2030년 인구는?', '5년 뒤 혼인 건수', '앞으로 어떻게 될까',"
        " '예측해 줘') — later steps use an official projection table or forecast from the past"
        " trend. Also asks whether a difference, trend or relation is statistically significant"
        " ('유의미한 차이야?', '상관이 있어?', '검정해 줘'), unless it asks the cause."
    )
ROUTE_Q = (
    "A Korean official-statistics (KOSIS) chatbot receives the new message (the conversation "
    "may be in the state). What kind of request is the new message?"
)
RELATIONS = ("new", "followup", "clarify_reply")

# 섞인 질문 (12/06 세진 결정 A): 원인 · 의견 · 범위 밖 물음에 통계 값 물음이 함께 있으면 통째로
# 거절하지 않고 수치 갈래로 — 답할 수 있는 부분은 답하고, 못 하는 부분만 답에서 밝힌다
ANSWERABLE_Q = (
    "Leave aside any part of the new message that cannot be answered with statistics values "
    "(a cause or reason, an opinion or judgement, or something that is not a statistic such "
    "as weather or stock prices). Does the new message also ask for a statistics value that "
    "could be looked up?"
)
ANSWERABLE = {
    "yes": (
        "Yes: it also asks for a value such as a count, a rate, whether something increased or "
        "decreased, or a comparison."
    ),
    "no": "No: every part asks only a cause, an opinion, or something outside these statistics.",
}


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
    qs: dict[str, dict[str, Any]] = {
        "route": {"instructions": ROUTE_Q, "criteria": ROUTES},
        "answerable": {"instructions": ANSWERABLE_Q, "criteria": ANSWERABLE},
    }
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
        ans = got.get("answerable")
        trace = {
            "model": model,
            "route": got["route"].choice,
            "confidence": got["route"].confidence,
            **({"relation": rel.choice, "relation_confidence": rel.confidence} if rel else {}),
            **({"answerable": ans.choice, "answerable_confidence": ans.confidence} if ans else {}),
        }
        return _mixed(Route(got["route"].choice, rel.choice if rel else "new", "jev", trace))
    except jev.JevUnavailable as e:
        logger.info("Jev 못 씀 → Qwen 이 갈래를 고름: %s", e)
        return _mixed(await _by_llm(state, qs, str(e)))


def _mixed(r: Route) -> Route:
    """거절 갈래인데 통계 값 물음도 있다(answerable yes) → 수치 갈래로, 못 하는 부분은 declined 로
    표시해 조회 담당 · 답 쓰기가 밝히게 한다 (12/06 결정 A). 고르기는 Jev, 코드는 옮기기만"""
    if r.route == "refuse" and r.trace.get("answerable") == "yes":
        return Route("numeric", r.relation, r.by, r.trace | {"declined": True})
    return r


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
