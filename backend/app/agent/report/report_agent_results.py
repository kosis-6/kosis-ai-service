from __future__ import annotations

import re
from typing import Any

from app.agent import report_agent
from app.agent import report_tools as tools
from app.services.language.josa import josa


def _refuse_reason(question: str) -> str:
    return next((w for w, pat in report_agent.REFUSE_HINTS if pat.search(question)), "")


def _ending_problem(action: str, args: dict, ctx: tools.Ctx, turns: list[dict]) -> str | None:
    """끝내는 행동이 약속을 어겼으면 고쳐 쓰라는 말.

    이유 없는 거절(사용자 말로도 이유를 못 고름), 질문 없는 되묻기, 사용자가 말한 지역 가운데
    무엇부터 할지 조회 전에 묻는 되묻기 (이 대화에 이미 있는 답 가운데 고르라는 되묻기는 맞다:
    '서울과 부산 중 하나만 담아줘').
    """
    if action == "refuse":
        if args.get("why") not in report_agent.REFUSE_REASONS and not _refuse_reason(ctx.question):
            return report_agent.REFUSE_WITHOUT_WHY
    if action == "ask_user":
        if not str(args.get("question") or "").strip():
            return report_agent.ASK_WITHOUT_QUESTION
        options = [str(o).strip() for o in args.get("options") or [] if str(o).strip()]
        named = [o for o in options if o in ctx.question]
        said = " ".join(f"{t.get('label') or ''} {t.get('question') or ''}" for t in turns)
        if (
            ctx.ask_stat_calls == 0
            and len(named) >= 2
            and len(named) == len(options)
            and not any(o in said for o in named)
        ):
            return report_agent.ASKED_WHICH_REGION
    return None


def _failed_message(action: str, ctx: tools.Ctx) -> str:
    """막힌 행동으로 끝날 때: 보고서가 비었거나 아직 글을 만들지 않아 못 한 것이면 그렇게 말한다."""
    report = ctx.report or {}
    if not report.get("items"):
        return report_agent.NO_ITEMS_YET
    if action == "revise_text" and report.get("status") != "ready":
        return report_agent.NOT_WRITTEN_YET
    return report_agent.ACTION_FAILED


def _done_after(action: str, ctx: tools.Ctx, done: set[str]) -> bool:
    """작은 수정 하나가 성공한 뒤 LLM 없이 끝낼지.

    만들기 요청이거나, 바꿔 담기의 빼기이거나, 말에 아직 하지 않은 다른 수정이 남았으면 이어 간다.
    """
    if ctx.wants_write:
        return False
    if action == "remove_item" and tools.CORRECTION.search(ctx.question):
        return False
    left = [
        a for a, ask in report_agent.EDIT_ASKS.items() if a not in done and ask.search(ctx.question)
    ]
    return not left


def _rule(ctx: tools.Ctx, rule: str, **detail: Any) -> None:
    """코드가 LLM 대신 정하거나 LLM 의 흐름을 바꾼 곳을 trace 에 남긴다 (평가에서 센다)."""
    ctx.code_rules.append({"rule": rule, **detail})


def _report_line(ctx: tools.Ctx) -> str:
    """지금 보고서에 담긴 것 (코드가 쓰는 말: 결과 이름만, 값은 쓰지 않는다)."""
    items = (ctx.report or {}).get("items") or []
    names = [tools._label(i["snapshot"]) or i["snapshot"].get("question") or "" for i in items]
    if not names:
        return "보고서가 비었어요."
    return f"내 보고서에 {len(names)}개가 있어요: " + ", ".join(names)


def _safe_message(message: str, seen: str, fallback: str) -> str:
    """에이전트가 쓴 말의 숫자는 도구 결과 · 사용자 말에 있던 것만 허용한다."""
    message = " ".join(str(message or "").split())
    allowed = set(report_agent.NUMBER.findall(seen))
    if not message or any(
        n not in allowed for n in report_agent.NUMBER.findall(report_agent.COUNT.sub("", message))
    ):
        return fallback
    return message


async def _context(ctx: tools.Ctx) -> dict[str, Any]:
    return {
        "user_message": ctx.question,
        "pending": ctx.saved.get("pending"),
        "report_requested": ctx.wants_write,
        "offer": ctx.saved.get("offer_topic")
        if ctx.saved.get("offer_turn") == ctx.turn_no
        else None,
        "waiting_for_confirm": await tools.describe(ctx, sorted(ctx.confirmable)),
        "ask_stat_left": tools.MAX_ASK_STAT,
        "turns": (turns := await tools.session_turns(ctx)),
        "last_answer_turn_id": turns[-1]["turn_id"] if turns else None,
        "report": tools.report_view(await tools.current_report(ctx)),
    }


def _choice_text(value: str) -> str:
    return "".join(re.findall(r"[가-힣A-Za-z0-9]+", value)).casefold()


CHOICE_JOINERS = re.compile(r"이랑|하고|그리고|랑|및|과|와")


def _option_turns(options: list[str], turns: list[dict], allowed: set[int]) -> dict[str, int]:
    """선택지마다 그 선택지가 가리키는 이 대화의 답 하나를 찾는다.

    답 이름(label)에서 먼저 찾고, 어느 답 이름에도 없으면 질문에서 찾는다. 답 하나에만 들어맞는
    선택지만 돌려준다.

    Args:
        options: 글자만 남긴 선택지 (_choice_text).
        turns: 이 대화의 답 목록 (session_turns).
        allowed: 고를 수 있는 답 id. 비면 담을 수 있는 답 전부.

    Returns:
        선택지에서 답 id로의 대응.
    """
    named = [
        (turn["turn_id"], _choice_text(turn["label"] or ""), _choice_text(turn["question"] or ""))
        for turn in turns
        if turn["reportable"] and (not allowed or turn["turn_id"] in allowed)
    ]
    found = {}
    for option in options:
        if len(option) < 2:
            continue
        matches = [tid for tid, label, _ in named if label and option in label]
        if not matches:
            matches = [tid for tid, _, question in named if question and option in question]
        if len(matches) == 1:
            found[option] = matches[0]
    return found


def _named_options(reply: str, options: list[str]) -> list[str]:
    """답이 선택지 여러 개를 이어 쓴 말이면 그 선택지들을 준다.

    긴 선택지부터 지워 나가고, 남는 글자가 '랑 · 과 · 그리고' 같은 잇는 말뿐일 때만 고른 것으로
    본다. '서울 말고 부산'처럼 다른 말이 섞이면 빈 목록이다.

    Args:
        reply: 글자만 남긴 사용자의 답.
        options: 글자만 남긴 선택지.

    Returns:
        고른 선택지 (선택지 순서대로).
    """
    rest, named = reply, set()
    for option in sorted(set(options), key=len, reverse=True):
        if len(option) >= 2 and option in rest:
            named.add(option)
            rest = rest.replace(option, "|")
    if not named or CHOICE_JOINERS.sub("", rest).replace("|", ""):
        return []
    return [option for option in dict.fromkeys(options) if option in named]


def _pending_add_action(ctx: tools.Ctx, context: dict) -> dict | None:
    pending = context.get("pending") or {}
    choice = report_agent.SELECT_AND_ADD.match(ctx.question)
    reply = _choice_text(choice["choice"] if choice else ctx.question)
    options = [_choice_text(option) for option in pending.get("options") or []]
    if not ctx.wants_add or len(reply) < 2:
        return None
    selected = [option for option in options if option.startswith(reply)]
    if len(selected) != 1:
        selected = _named_options(reply, options)
    choices = _option_turns(options, context["turns"], ctx.confirmable)
    if not selected or len(set(choices.values())) < 2 or any(o not in choices for o in selected):
        return None
    turn_ids = list(dict.fromkeys(choices[option] for option in selected))
    return {"action": "add_item", "args": {"turn_ids": turn_ids}}


def multiple_choice(ctx: tools.Ctx, clar: dict, turns: list[dict]) -> dict:
    """선택지가 모두 이 대화의 서로 다른 답을 가리키면 여러 개를 함께 고를 수 있게 표시한다.

    '담기 · 그만두기', '광주광역시 · 경기도 광주시'처럼 답을 가리키지 않는 선택지는 하나만 고른다.

    Args:
        ctx: 이번 요청의 도구 상태.
        clar: 되묻기 (kind, prompt, options).
        turns: 이 대화의 답 목록 (session_turns).

    Returns:
        multiple 을 붙인 되묻기. 해당하지 않으면 받은 그대로.
    """
    options = list(dict.fromkeys(_choice_text(o) for o in clar.get("options") or []))
    allowed = set(ctx.new_candidates) | ctx.confirmable
    choices = _option_turns(options, turns, allowed)
    if len(options) >= 2 and len(choices) == len(options) and len(set(choices.values())) >= 2:
        return {**clar, "multiple": True}
    return clar


def _outside_note(question: str, answer: str) -> str | None:
    """요청에 인구 분야 밖 주제가 섞였는데 답이 그 부분을 말하지 않으면 뺀다고 밝히는 한 문장."""
    found = report_agent.OUTSIDE_PART.search(question)
    if not found:
        return None
    part = found.group(0).strip()
    if part in answer or "범위" in answer:
        return None
    return f"{josa(f"'{part}'", '은는')} 인구 통계가 아니라 보고서에 넣지 않아요."


def _changed(trace: list[dict]) -> bool:
    """이번 요청에서 보고서를 바꾼 도구가 하나라도 성공했나."""
    for step in trace:
        result = step.get("result")
        failed = isinstance(result, dict) and result.get("error") and not result.get("added")
        if step.get("action") in report_agent.CHANGES and "result" in step and not failed:
            return True
    return False


def _says_no(question: str) -> bool:
    """만들기를 거절하거나 미루는 말인지 본다.

    '괜찮아요', '보고서는 됐어', '나중에'가 해당한다. 교정하는 '아니 서울 거'는 해당하지 않는다.
    """
    return bool(
        tools.CANCEL_CONFIRMATION.fullmatch(question) or tools.DEFERS_WRITE.search(question)
    )


def _reply(ctx: tools.Ctx, end: dict, changed: bool = True) -> tuple[str, dict | None]:
    """에이전트가 끝날 때 사용자에게 보일 답을 만든다.

    Args:
        ctx: 이번 요청의 도구 상태.
        end: 끝낼 때 고른 행동.
        changed: 이번 요청에서 보고서가 바뀌었는지. 바뀌지 않았으면 거절 안내나 지금 담긴 답을
            알린다.

    Returns:
        답 문장과 보고서. 보고서가 없으면 None.
    """
    kind = end.get("end")
    seen = end.get("seen") or ""
    if kind == "refuse":
        reason = end.get("why") or _refuse_reason(ctx.question)
        why = tools.REFUSE_WHY.get(reason, "")
        empty = not (ctx.report or {}).get("items")
        fallback = why or (report_agent.NO_ITEMS_YET if empty else report_agent.REFUSE_FALLBACK)
        return _safe_message(end.get("message") or why, seen, fallback), None
    if kind == "ask_user":
        options = [str(o)[:60] for o in end.get("options") or [] if str(o).strip()][:4]
        question = _safe_message(end.get("question"), seen, "어떻게 할까요?")
        clar = {"kind": "report_choice", "prompt": question, "options": options}
        return question, clar
    if ctx.declined and not ctx.added_now:
        fallback = report_agent.DECLINED
    elif changed:
        fallback = report_agent.DONE_FALLBACK
    else:
        fallback = report_agent.DECLINED if _says_no(ctx.question) else _report_line(ctx)
    return _safe_message(end.get("message"), seen, fallback), None
