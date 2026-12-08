from __future__ import annotations

import re
from typing import Any

from app.agent import report_agent
from app.agent import report_tools as tools
from app.agent.report import report_agent_loop, report_agent_results
from app.services.reporting import reports

QUESTION = (
    "이 대화에서 조회한 결과 중 보고서에 담을 것을 골라 주세요. 여러 개를 함께 고를 수 있어요."
)
ADDED = "고른 결과를 보고서에 담았어요. 만들려면 '보고서 만들어줘'라고 말씀해 주세요."
OPTION_LIMIT = 60
LONG_LABEL = 40
FULL_QUESTION = 8
BARE_WRITE = re.compile(
    r"(?:보고서|리포트|레포트|pdf)(?:\s*파일)?(?:\s*(?:로|으로|를|을|좀|하나))?"
    r"|(?:만들|작성|생성|정리|뽑|써|쓰)[가-힣]*"
    r"|좀|한\s*번|하나|새로|주세요|줘|봐|요",
    re.I,
)
CONTENT = re.compile(r"[가-힣A-Za-z0-9]")
ALL = re.compile(
    r"\s*(?:다|전부|모두|전체)(?:\s*(?:다|담아|넣어|골라|선택|해)[가-힣]*)?\s*[.!]*\s*"
)
ADD_TAIL = re.compile(
    r"\s*(?:만|을|를|은|는)?\s*(?:담아|담기|넣어|추가해|포함해|골라|선택)[가-힣]*\s*[.!]*\s*$"
)


def bare_write(question: str) -> bool:
    """담을 내용을 말하지 않고 보고서만 만들어 달라는 말인지 본다.

    보고서 · 만들기 낱말과 '좀 · 줘 · 봐' 같은 말을 지우고 남는 글자가 없으면 그렇다.

    Examples:
        >>> bare_write("보고서로 만들어줘봐")
        True
        >>> bare_write("이거 보고서로 만들어줘")
        False
    """
    return not CONTENT.search(BARE_WRITE.sub(" ", question))


def _option_text(turn: dict, used: set[str]) -> str:
    """답 하나를 가리키는 선택지 글.

    답 이름을 쓰되, 이름이 여러 결과를 이은 것이거나 길면 사용자가 한 질문을 쓴다. '남자는?'처럼
    짧은 이어 묻기는 질문만으로 뜻을 알 수 없어 이름을 쓴다. 앞 선택지와 겹치면 질문을 붙인다.
    """
    label = (turn["label"] or "").strip()
    question = (turn["question"] or "").strip()
    both = f"{label} · {question}" if label and question else ""
    long_label = " · " in label or len(label) > LONG_LABEL
    asked = len(report_agent_results._choice_text(question)) >= FULL_QUESTION
    first = question if long_label and asked else label
    for text in (first, label, both, question):
        text = text[:OPTION_LIMIT].strip()
        if text and report_agent_results._choice_text(text) not in used:
            return text
    base = (label or question or "결과")[: OPTION_LIMIT - 5].strip()
    n = 2
    while report_agent_results._choice_text(f"{base} ({n})") in used:
        n += 1
    return f"{base} ({n})"


def _picks(turns: list[dict]) -> list[dict[str, Any]]:
    picks: list[dict[str, Any]] = []
    used: set[str] = set()
    for turn in turns:
        text = _option_text(turn, used)
        used.add(report_agent_results._choice_text(text))
        picks.append({"option": text, "turn_id": turn["turn_id"]})
    return picks


async def ask(ctx: tools.Ctx, saved: dict) -> dict[str, Any] | None:
    """주제 없이 보고서를 만들어 달라고 하면 이 대화의 답을 코드가 선택지로 묻는다.

    LLM이 선택지를 쓰면 주제로 묶거나('통근·통학 인구') 답을 가리키지 않는 선택지('전체 종합')를
    만들어 여러 개를 고를 수 없다. 그래서 담을 수 있는 답마다 선택지 하나를 만들고 답 id를 함께
    남긴다. 되묻는 중 · 제안에 답하는 중 · 이미 담긴 보고서가 있으면 None 이라 에이전트가 처리한다.

    Args:
        ctx: 이번 요청의 도구 상태.
        saved: 앞 요청에서 저장한 에이전트 상태.

    Returns:
        ask_user 끝. picks 에 선택지와 답 id가 있다. 해당하지 않으면 None.
    """
    if saved.get("pending") or not ctx.wants_write or ctx.declined:
        return None
    if saved.get("offer_turn") is not None and saved.get("offer_turn") == ctx.turn_no:
        return None
    if not bare_write(ctx.question):
        return None
    current = await tools.current_report(ctx)
    if current is not None and current.get("items"):
        return None
    turns = [turn for turn in await tools.session_turns(ctx) if turn["reportable"]]
    if len(turns) < 2:
        return None
    picks = _picks(turns[-reports.MAX_ITEMS :])
    report_agent_results._rule(ctx, "ask_picks", count=len(picks))
    return {
        "end": "ask_user",
        "question": QUESTION,
        "options": [p["option"] for p in picks],
        "picks": picks,
        "seen": QUESTION,
    }


def chosen(question: str, picks: list[dict]) -> list[int]:
    """선택지를 고른 답이면 고른 답 id들을 준다.

    선택지 하나, 화면에서 여러 개를 골라 이어 보낸 말('A, B'), '다 · 전부'를 읽는다.

    Args:
        question: 되물은 말에 대한 사용자의 답.
        picks: 되물을 때 남긴 선택지와 답 id.

    Returns:
        고른 답 id (선택지 순서대로). 선택지를 고른 말이 아니면 빈 목록.
    """
    if ALL.fullmatch(question):
        return [int(p["turn_id"]) for p in picks]
    by_text = {report_agent_results._choice_text(p["option"]): int(p["turn_id"]) for p in picks}
    reply = report_agent_results._choice_text(ADD_TAIL.sub("", question))
    if reply in by_text:
        return [by_text[reply]]
    named = report_agent_results._named_options(reply, list(by_text))
    return list(dict.fromkeys(by_text[option] for option in named))


async def make(ctx: tools.Ctx, turn_ids: list[int], trace: list[dict]) -> dict[str, Any]:
    """고른 답을 담고, 만들어 달라는 요청이면 보고서까지 만든다. LLM을 부르지 않는다.

    고른 답은 새 보고서에 한 번에 담는다. 하나라도 담을 수 없으면 아무것도 담지 않는다.

    Args:
        ctx: 이번 요청의 도구 상태.
        turn_ids: 고른 답 id.
        trace: 처리 기록을 담을 list.

    Returns:
        finish 끝.
    """
    report_agent_results._rule(ctx, "picked", turn_ids=turn_ids)
    try:
        ctx.report = await reports.create(ctx.user_id, turn_ids=turn_ids, session_id=ctx.sid)
    except reports.ReportError as e:
        trace.append(
            {
                "action": "add_item",
                "args": {"turn_ids": turn_ids},
                "result": {"error": e.message},
                "by": "code",
            }
        )
        return {"end": "finish", "message": e.message}
    ctx.added_now.extend(turn_ids)
    trace.append(
        {
            "action": "add_item",
            "args": {"turn_ids": turn_ids},
            "result": {"added": turn_ids},
            "by": "code",
        }
    )
    if not ctx.wants_write:
        return {"end": "finish", "message": ADDED}
    result = await tools._generate(ctx, ctx.report["id"], None)
    trace.append({"action": "write_report", "args": {}, "result": result, "by": "code"})
    failed = bool(result.get("error"))
    return {
        "end": "finish",
        "message": report_agent.ACTION_FAILED if failed else report_agent_loop.WROTE,
    }
