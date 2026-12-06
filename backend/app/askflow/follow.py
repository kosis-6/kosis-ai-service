"""이어 묻기 (세진 12/05: 대화 기록은 끊지 않고 최근 10턴, 갈래 고르기는 Jev).

그래프 앞에서 한 번 돈다. 앞 대화가 있으면
  1. Jev 가 새 말의 갈래를 고른다
     (new · followup · clarify_reply · chart · summary · explain · unclear).
     clarify_reply 는 마지막 턴이 되묻기일 때만 선택지에 넣는다 (입력 정보 — 고쳐 쓰기가 아님).
  2. 다시 써야 하는 갈래(new · followup · clarify_reply)면 LLM(prompts/follow.md)이 혼자 읽어도
     뜻이 완전한 질문으로 다시 쓴다 → 부른 쪽이 그 문장을 첫 질문처럼 그래프에 넣는다.
     Jev 가 실패하면 LLM 이 갈래까지 정한다.
  3. chart · summary · explain · unclear 는 그래프를 돌지 않고 기록으로 답한다
     (값을 새로 만들지 않음).
코드는 LLM · Jev 결과를 고쳐 쓰지 않는다. 계약(빈 질문 · 스키마)에 걸리면 이유를 붙여 한 번 다시
묻고, 그래도 안 되면 사용자 말 그대로 첫 질문처럼 처리하며 그렇게 했다고 밝힌다.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.askflow import jev, prompts, respond
from app.askflow.llm import chat_json

logger = logging.getLogger(__name__)

MAX_TURNS = 10
REWRITE = ("new", "followup", "clarify_reply")
RELATIONS = ("new", "followup", "clarify_reply", "chart", "summary", "explain", "unclear")
LOST_NOTICE = "앞 대화를 이어받지 못해 이 말만으로 답했습니다."
UNCLEAR_TEXT = "앞 대화의 어떤 내용을 말씀하시는지 알려 주세요."

CRITERIA = {
    "clarify_reply": (
        "The last chatbot turn asked the user a clarifying question, and the new message "
        "answers it "
        "(a region, one or several of the offered options, agreement to or a change of a proposed "
        "definition)."
    ),
    "followup": (
        "The new message changes or adds part of the earlier question's conditions "
        "(region, period, "
        "sex, age, ranking, comparison target, number display), refers to earlier answers ('거기', "
        "'1위', '두 곳'), or asks to compare, rank or total what several earlier turns asked."
    ),
    "new": (
        "The new message is a complete statistics question on its own, or asks a different "
        "indicator, or ignores a pending clarifying question to ask something else. "
        "Questions about "
        "causes of social trends ('왜 줄었어') also go here."
    ),
    "chart": "Only asks to redraw the last answer as a different chart shape (막대, 선).",
    "summary": "Asks to summarize or wrap up what has been answered so far.",
    "explain": (
        "Asks about the chatbot's own previous answer: meaning of a term, the source table, "
        "or how a "
        "value was calculated. Not about causes of social trends."
    ),
    "unclear": "Even with the conversation it cannot be told what the message refers to.",
}
RELATION_Q = (
    "A Korean population-statistics chatbot conversation is in the state. "
    "How does the user's new message relate to the earlier conversation?"
)
# 한 말에 요청이 둘 섞일 수 있다 (12/07 세진: "17세가 어린이야? 14세까지만" — 갈래를 하나만 고르니
# '설명'이 되고 다시 계산을 버림). 갈래 고르기와 함께 요청 종류를 예/아니오로 따로 묻고, 둘을 합치는
# 순서만 코드가 정한다: 다시 계산이 있으면 다시 계산이 본 답, 설명 요청은 그 앞에 붙는 말.
YES_NO = {"yes": "Yes", "no": "No"}
INTENT_Q = {
    "recompute": {
        "instructions": (
            "Does the new message ask to compute the earlier answer again under different or added "
            "conditions (another region, period, sex, age range, definition, comparison target), "
            "including when it rejects or disputes a definition or range the previous answer used "
            "and says which one to use instead?"
        ),
        "criteria": YES_NO,
    },
    "explain": {
        "instructions": (
            "Does the new message ask about the chatbot's previous answer itself: why it used a "
            "definition, range, source table or calculation, or what a term in it means?"
        ),
        "criteria": YES_NO,
    },
}
SHAPE_Q = {
    "instructions": "If the new message asks for a chart shape, which one?",
    "criteria": {
        "line": "A line chart (선 그래프, 꺾은선)",
        "bar": "A bar chart (막대 그래프)",
        "none": "No chart shape is asked",
    },
}
SCHEMA = {
    "type": "object",
    "properties": {
        "relation": {"type": "string", "enum": list(RELATIONS)},
        "question": {"type": "string"},
        "chart": {"type": ["string", "null"]},
        "refers_to": {"type": "array", "items": {"type": "integer"}},
        "kept_from_user": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
    "required": ["relation", "question", "kept_from_user", "reason"],
}


@dataclass
class Follow:
    relation: str
    question: str  # 그래프에 넣을 완전한 질문 (다시 쓰지 않는 갈래는 "")
    said: str  # 사용자가 쓴 말 그대로
    chart: str | None = None
    refers_to: list[int] = field(default_factory=list)  # 다시 쓰기가 가리킨 앞 턴 번호 (1부터)
    by: str = "jev"  # 갈래를 누가 골랐나: jev | llm | none
    confidence: float | None = None
    # 다시 계산하면서 직전 답의 기준 설명도 원할 때: 답 앞에 붙일 말 (직전 답의 가정 · 지표 · 출처)
    explain_lead: str | None = None
    notices: list[str] = field(default_factory=list)
    trace: dict[str, Any] = field(default_factory=dict)


# ── 기록 → 글 ─────────────────────────────────────────────────────────


def history_text(turns: list[dict]) -> str:
    """기록을 LLM · Jev 가 읽을 글로. 고르거나 지우지 않고 모양만 바꾼다.
    사용자가 말한 것과 시스템이 고른 값(최신 시점 등)을 칸으로 나눠 보여 준다."""
    lines = []
    for k, t in enumerate(turns, 1):
        if t.get("status") == "clarify":
            opts = t.get("options") or []
            opt = f" (options: {' / '.join(map(str, opts))})" if opts else ""
            lines.append(
                f"[turn {k}] user said: {t.get('said')}\n"
                f"         question used: {t.get('asked')}\n"
                f'[the chatbot asked the user]: "{t.get("headline")}"{opt}'
            )
            continue
        facts = "; ".join(
            " · ".join(
                str(x)
                for x in (f.get("region"), f.get("period"), f.get("label"), f.get("text"))
                if x
            )
            for f in t.get("facts") or []
        )
        lines.append(
            f"[turn {k}] user said: {t.get('said')}\n"
            f"         question used: {t.get('asked')}\n"
            f'         result: {t.get("status")} - "{t.get("headline")}"\n'
            f"         values shown (chosen by the system, not said by the user): {facts or '-'}\n"
            f"         tables: {', '.join(t.get('tables') or []) or '-'}"
        )
    return "\n".join(lines)


def _state_text(turns: list[dict], question: str) -> str:
    return f"<conversation>\n{history_text(turns)}\n</conversation>\nnew message: {question}"


# ── 갈래 고르기 + 다시 쓰기 ─────────────────────────────────────────────


async def decide(question: str, stored: dict | None) -> Follow | None:
    """앞 대화가 없으면 None (부른 쪽이 지금처럼 처리)."""
    turns = list((stored or {}).get("turns") or [])[-MAX_TURNS:]
    if not turns:
        return None
    state = _state_text(turns, question)
    last_clarify = turns[-1].get("status") == "clarify"
    criteria = {k: v for k, v in CRITERIA.items() if last_clarify or k != "clarify_reply"}
    fol = Follow(relation="", question="", said=question)
    try:
        got, model = await jev.choose(
            state,
            {
                "relation": {"instructions": RELATION_Q, "criteria": criteria},
                "shape": SHAPE_Q,
                **INTENT_Q,
            },
        )
        rel, shape = got["relation"], got["shape"]
        fol.relation, fol.confidence = rel.choice, rel.confidence
        intents = {k: got[k].choice == "yes" for k in INTENT_Q if k in got}
        fol.trace["intents"] = {
            k: {"choice": got[k].choice, "confidence": got[k].confidence}
            for k in INTENT_Q
            if k in got
        }
        _combine(fol, intents, stored)
        fol.chart = shape.choice if shape.choice != "none" else None
        fol.trace["jev"] = {
            "model": model,
            "relation": rel.choice,
            "confidence": rel.confidence,
            "probabilities": rel.probabilities,
            "shape": shape.choice,
        }
    except jev.JevUnavailable as e:
        logger.warning("Jev 실패 → LLM 이 갈래까지: %s", e)
        fol.by = "llm"
        fol.trace["jev_error"] = str(e)
    if fol.relation and fol.relation not in REWRITE:
        return fol
    await _rewrite(fol, state)
    return fol


def _combine(fol: Follow, intents: dict[str, bool], stored: dict | None) -> None:
    """갈래 하나 + 요청 예/아니오를 합친다 (순서 규칙만, 판단은 Jev).
    - 다시 계산 요청이 있는데 갈래가 다시 쓰지 않는 갈래(설명 · 차트 · 요약 · 모름)면 followup 으로
    - 다시 계산과 함께 설명도 원하면(갈래가 explain 이었거나 explain 예) 직전 답의 기준을 답 앞에"""
    first = fol.relation
    if intents.get("recompute") and first not in REWRITE:
        fol.relation = "followup"
        fol.trace["combined"] = f"{first} + 다시 계산 → followup"
    wants_explain = first == "explain" or intents.get("explain")
    if fol.relation in REWRITE and fol.relation != "clarify_reply" and wants_explain:
        last = (stored or {}).get("last") or {}
        if lead := _basis_lead(last):
            fol.explain_lead = lead
            fol.trace["explain_lead"] = True


def _basis_lead(last: dict) -> str | None:
    """직전 답이 쓴 가정 · 지표를 한 문단으로 (기록에 있는 글만 옮김)"""
    basis = (last.get("resp") or {}).get("basis") or {}
    parts = [t for a in basis.get("assumptions") or [] if (t := _assumption_text(a))]
    parts += [t for m in basis.get("metrics") or [] if (t := _metric_text(m))]
    if not parts:
        return None
    return "앞 답은 이렇게 보았습니다: " + " / ".join(parts[:4])


async def _rewrite(fol: Follow, state: str) -> None:
    decided = f"\ndecided relation: {fol.relation}" if fol.relation else ""
    system = prompts.load("follow")
    why = ""
    for attempt in range(2):
        user = state + decided + (f"\n(previous output was rejected: {why})" if why else "")
        try:
            res = await chat_json(system, user, SCHEMA, node="follow")
        except Exception as e:  # noqa: BLE001 — 모델 실패: 사용자 말 그대로 (아래)
            fol.trace["rewrite_error"] = f"{type(e).__name__}: {e}"[:200]
            break
        out = res.data
        fol.notices += [n for n in res.notices if n not in fol.notices]
        fol.trace[f"rewrite_{attempt}"] = {"model": res.model, **out}
        relation = fol.relation or out.get("relation")
        q = " ".join(str(out.get("question") or "").split())
        if relation in REWRITE and not q:
            why = f"relation is {relation} but question is empty"
            continue
        fol.relation, fol.question = relation, q
        fol.refers_to = [n for n in out.get("refers_to") or [] if isinstance(n, int)]
        if not fol.chart and out.get("chart") in ("line", "bar"):
            fol.chart = out["chart"]
        return
    # 다시 쓰지 못함: 사용자 말 그대로 첫 질문처럼, 그렇게 했다고 밝힌다
    fol.trace["lost"] = True
    fol.relation, fol.question = "new", fol.said
    fol.notices.append(LOST_NOTICE)


PREV_TABLES = 3


def context(fol: Follow, stored: dict | None) -> dict | None:
    """그래프에 넘길 앞 대화 정보 (구조 C, 세진 12/05): 앞 턴이 쓴 표를 표 고르기에 참고로.
    다시 쓰기가 가리킨 턴(refers_to)의 표, 없으면 가장 최근 수치 답의 표.
    쓸지는 표 고르기 LLM 이 정한다."""
    turns = list((stored or {}).get("turns") or [])[-MAX_TURNS:]
    picked = [turns[n - 1] for n in fol.refers_to if 1 <= n <= len(turns)]
    if not picked:
        picked = [t for t in reversed(turns) if t.get("status") == "answered" and t.get("tables")][
            :1
        ]
    out: list[dict] = []
    for t in picked:
        for tbl in t.get("tables") or []:
            if tbl not in [o["tbl_id"] for o in out]:
                out.append({"tbl_id": tbl, "asked": t.get("asked") or t.get("said")})
    conds = [
        {"asked": t.get("asked") or t.get("said"), **t["conditions"]}
        for t in picked
        if t.get("conditions")
    ]
    ctx: dict = {}
    if out:
        ctx["prev_tables"] = out[:PREV_TABLES]
    if conds:
        ctx["prev_conditions"] = conds[:2]
    return ctx or None


def mark(state: dict, fol: Follow) -> dict:
    """그래프 결과에 이어 묻기 기록 · 주의 문구를 붙인다 (trace 맨 앞에 follow).
    설명도 원한 말이면 직전 답의 기준을 답 앞에 붙인다 (응답 모양만, 값 · 판단은 그대로)."""
    ans = state.get("answer") or {}
    if fol.explain_lead and ans.get("text"):
        state = {**state, "answer": {**ans, "text": f"{fol.explain_lead}\n\n{ans['text']}"}}
    return {
        **state,
        "notices": [*fol.notices, *(state.get("notices") or [])],
        "trace": [_trace(fol), *(state.get("trace") or [])],
    }


def _trace(fol: Follow) -> dict:
    return {
        "node": "follow",
        "model": "jev" if fol.by == "jev" else "llm",
        "status": fol.relation,
        "out": {"said": fol.said, "question": fol.question, "chart": fol.chart, **fol.trace},
    }


# ── 그래프를 돌지 않는 갈래: 기록으로 답 ─────────────────────────────────


def reply(fol: Follow, stored: dict | None, sid: str) -> dict[str, Any]:
    """chart · summary · explain · unclear → respond.build 와 같은 모양의 응답."""
    turns = list((stored or {}).get("turns") or [])[-MAX_TURNS:]
    last = (stored or {}).get("last") or {}
    base: dict[str, Any] = {
        "status": "answered",
        "answer": "",
        "question": fol.said,
        "summary": None,
        "facts": [],
        "basis": {},
        "chart": None,
        "clarification": None,
        "refusal": None,
        "sources": [],
        "notice": " ".join(fol.notices) or None,
        "session_id": sid,
        "figures": None,
        "tables": None,
        "trace": [_trace(fol)],
    }
    if fol.relation in ("chart", "explain") and not last:
        fol.relation = "unclear"
    if fol.relation == "chart":
        return _chart_reply(base, fol, last)
    if fol.relation == "explain":
        return _explain_reply(base, last)
    if fol.relation == "summary":
        done = [t for t in turns if t.get("status") == "answered" and t.get("headline")]
        if done:
            lines = [f"{i}. {t['headline']}" for i, t in enumerate(done, 1)]
            text = "지금까지 답한 내용입니다.\n" + "\n".join(lines)
            return {
                **base,
                "answer": text,
                "summary": {"headline": text.split("\n")[0], "points": lines[:4], "cautions": []},
            }
        fol.relation = "unclear"
    asked = list(dict.fromkeys(t.get("asked") for t in reversed(turns) if t.get("asked")))[:3]
    return {
        **base,
        "status": "clarify",
        "answer": UNCLEAR_TEXT,
        "clarification": {"kind": "route", "prompt": UNCLEAR_TEXT, "options": asked},
        "trace": [_trace(fol)],
    }


def _chart_reply(base: dict, fol: Follow, last: dict) -> dict:
    want = {**(last.get("chart_want") or {}), "type": fol.chart}
    chart = respond._chart(last.get("shown") or [], want) if fol.chart else None
    resp = {
        **base,
        **(last.get("resp") or {}),
        "trace": base["trace"],
        "session_id": base["session_id"],
    }
    if chart:
        resp["chart"] = chart
        resp["answer"] = (last.get("resp") or {}).get("answer") or ""
        return resp
    # 그리지 못한 이유는 셀 수 있는 사실(값 개수)만 말한다. 앞 턴들을 묶어 그릴지는 판단이라
    # 여기서 하지 않는다 (사용자가 다시 물으면 follow 가 이어 묻기로 다시 쓴다)
    values = sum(
        1
        for s in last.get("shown") or []
        for c in s.get("cells") or []
        if c.get("value") is not None
    )
    note = (
        "직전 답은 값이 하나라 그래프로 그릴 수 없습니다. 여러 지역이나 연도를 함께 물어보시면 "
        "그래프로 보여 드립니다."
        if values < 2
        else "요청하신 모양으로는 그릴 수 없어 직전 답을 그대로 보여 드립니다."
    )
    # 안내는 말풍선에만 (notice 에도 넣으면 화면에 같은 문장이 두 번 보임 — UI 세션 12/05)
    resp["answer"] = note
    resp["summary"] = {"headline": note, "points": [], "cautions": []}
    resp["notice"] = base.get("notice")
    return resp


def _explain_reply(base: dict, last: dict) -> dict:
    """직전 답의 출처 · 지표 · 가정을 사람이 읽는 말로 (새 값 · 새 판단 없음).
    답 쓰기가 쓴 근거 문장(summary.points)은 화면의 '수치와 계산식 보기'로 그대로 넘긴다."""
    prev = last.get("resp") or {}
    basis = prev.get("basis") or {}
    lines = []
    for s in prev.get("sources") or []:
        lines.append(f"출처: {s.get('name')}" + (f" ({s['basis']})" if s.get("basis") else ""))
    for m in basis.get("metrics") or []:
        if text := _metric_text(m):
            lines.append(f"지표: {text}")
    for a in basis.get("assumptions") or []:
        if text := _assumption_text(a):
            lines.append(f"가정: {text}")
    points = list((prev.get("summary") or {}).get("points") or [])
    head = "직전 답의 근거입니다."
    return {
        **base,
        "answer": "\n".join([head, *lines]),
        "sources": prev.get("sources") or [],
        "basis": basis,
        "summary": {"headline": head, "points": points[:4], "cautions": []},
    }


def _assumption_text(a: Any) -> str:
    """계획의 가정 칸 {what, chosen, why} → '무엇: 고른 것 (이유)'. 글 칸만 옮긴다."""
    if isinstance(a, str):
        return a
    if not isinstance(a, dict):
        return ""
    what, chosen, why = (str(a.get(k) or "") for k in ("what", "chosen", "why"))
    head = f"{what}: {chosen}" if what and chosen else what or chosen
    return f"{head} ({why})" if head and why else head or why


def _metric_text(m: Any) -> str:
    """계획의 지표 칸 → '이름 (설명)'. 이름 · 설명 칸만 옮기고 식 · 종류 같은 내부 칸은 뺀다."""
    if isinstance(m, str):
        return m
    if not isinstance(m, dict):
        return ""
    name = m.get("name") or ""
    note = m.get("note") or m.get("definition") or ""
    return f"{name} ({note})" if name and note else name or note


# ── 기록 남기기 ─────────────────────────────────────────────────────────


def _conditions(state: dict | None) -> dict | None:
    """계획의 값별 조건(무엇 · 지역 · 시점 · 나눔)과 가정 · 지표 정의 — 기록에 있는 글만 옮김"""
    plan = (state or {}).get("plan") or {}
    values = [
        {k: v.get(k) for k in ("measure", "region", "period", "breakdown") if v.get(k) is not None}
        for v in plan.get("values") or []
        if isinstance(v, dict)
    ]
    if not values:
        return None
    return {
        "values": values[:6],
        "assumptions": [t for a in plan.get("assumptions") or [] if (t := _assumption_text(a))][:6],
        "metrics": [t for m in plan.get("metrics") or [] if (t := _metric_text(m))][:4],
    }


def remember(
    stored: dict | None, said: str, fol: Follow | None, state: dict | None, resp: dict
) -> dict[str, Any]:
    """세션에 더할 칸: turns(최근 10턴) · last(직전 수치 답 — chart · explain 용)."""
    turns = list((stored or {}).get("turns") or [])
    clar = resp.get("clarification") or {}
    turn = {
        "said": said,
        "asked": resp.get("question") or said,
        "relation": fol.relation if fol else "first",
        "status": resp.get("status"),
        "headline": clar.get("prompt") or (resp.get("answer") or "").split("\n")[0][:200],
        "options": clar.get("options") or [],
        "tables": [s.get("tbl_id") for s in resp.get("sources") or [] if s.get("tbl_id")][:3],
        "facts": [
            {k: f.get(k) for k in ("label", "region", "period", "text")}
            for f in (resp.get("facts") or [])[:8]
        ],
        "chart": (resp.get("chart") or {}).get("type"),
        # 그 턴 계획이 정한 조건 (12/07 세진: 같은 대화에서 정한 연령 정의 · 성별 · 분류는 사용자가
        # 바꾸라고 하지 않는 한 이어 묻기에서도 그대로 — 계획 LLM 이 보도록 넘긴다)
        "conditions": _conditions(state),
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    out: dict[str, Any] = {"turns": [*turns, turn][-MAX_TURNS:], "last": (stored or {}).get("last")}
    if state is not None and resp.get("status") == "answered":
        out["last"] = {
            "shown": (state.get("facts") or {}).get("shown") or [],
            "chart_want": (state.get("answer") or {}).get("chart"),
            "resp": {
                k: resp.get(k)
                for k in (
                    "status",
                    "answer",
                    "question",
                    "summary",
                    "facts",
                    "basis",
                    "chart",
                    "sources",
                    "figures",
                )
            },
        }
    return out
