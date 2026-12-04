"""보고서 에이전트의 도구 (명세서 7.3)

에이전트(LLM)는 다음 행동만 고르고, 검사는 모두 여기 코드가 한다.
  - 담을 수 있는 답(reportable) · 본인 답만 담긴다 (reports 서비스가 다시 확인)
  - 이번 요청에서 새로 조회했거나(ask_stat) 다른 대화에서 찾은(find_turns all) 답은
    사용자가 확인하기 전에는 담지 못한다: ask_user 로 물은 뒤 다음 요청에서만 담긴다
  - ask_stat 은 한 요청에 MAX_ASK_STAT 번까지
"""

from __future__ import annotations

import math
import re
from importlib import import_module

from app.agent.report import report_tool_context, report_tool_edits
from app.services.llm.hcx_client import HcxError

MAX_ASK_STAT = 3


# 사용자 말에 이런 요청이 있어야 그 도구가 움직인다
# (LLM이 시키지 않은 일을 하지 않게)
ASKS_WRITE = re.compile(r"만들|써|쓰|작성|정리|생성|뽑|(?:보고서|리포트|레포트|pdf)로", re.I)


DEFERS_WRITE = re.compile(
    r"(?:보고서|리포트|레포트)\s*(?:(?:작성|생성|만들기)\s*)?(?:는|은|를|을)?\s*"
    r"(?:나중(?:에)?|다음에|됐|필요\s*없|잠깐\s*보류|보류)"
    r"|(?:만들|쓰|작성하?|정리하?|생성하?)\s*지\s*(?:마|말|않)"
    r"|(?<![가-힣])안\s*(?:만들|쓰|작성|생성)"
)


ADD_ONLY = re.compile(r"(?:담|넣)(?:기\s*(?:까지)?|아|어)\s*만|(?:추가|포함)만")


CANCEL_CONFIRMATION = re.compile(
    r"\s*(?:아니(?:요)?|괜찮(?:아(?:요)?|습니다)|됐(?:어(?:요)?|습니다)|그만(?:두기|둘래요?)?|취소(?:해\s*줘)?)"
    r"[\s.!?…]*"
)


def carried_write(saved: dict, question: str) -> bool:
    """앞 요청의 '만들어 달라'를 되묻기 너머로 이어받았나: 되물었고(pending) 그 요청이 만들기
    였으며(wants_write) 지금 답이 거절("괜찮아요" · "아니")이 아닐 때"""
    from app.agent.report_router import NO

    return bool(saved.get("pending") and saved.get("wants_write")) and not NO.search(question)


ASKS_REVISE = re.compile(
    r"짧게|간단|간결|간략|축약|길게|자세|요약|문체|말투|어투|표현|다듬|줄여|늘려"
    r"|다시\s*(?:써|쓰|정리|작성)"
    # "결론부터 나오게 해줘"는 담은 결과의 순서가 아니라 문장 고치기
    r"|(?:결론|요점|핵심)(?:을|이|만)?\s*(?:부터|먼저|앞)"
)


ASKS_SHORTER = re.compile(
    r"(?:짧게|간단히|간단하게|간결하게|간략히|축약|줄여)(?!\s*(?:말고|하지\s*마))"
)


# 만든 보고서에 담을 때 묻는 두 선택지 (11/29 세진 '다': 기존 보고서에 더할지 새 보고서로 만들지)
WHERE_EXISTING, WHERE_NEW = "기존 보고서에 더하기", "새 보고서로 만들기"


WHERE_OPTIONS = [WHERE_EXISTING, WHERE_NEW]


PICKS_EXISTING = re.compile(r"기존|그\s*보고서|거기|원래|더해|더하|추가")


PICKS_NEW = re.compile(r"새\s*보고서|새로|따로|새\s*거|별도")


def where_choice(question: str) -> str | None:
    """'기존 보고서에 더하기' · '새 보고서로 만들기'(또는 그런 뜻의 말) → existing · new"""
    q = " ".join(question.split())
    new, old = bool(PICKS_NEW.search(q)), bool(PICKS_EXISTING.search(q))
    if new and not old:
        return "new"
    if old and not new:
        return "existing"
    return None


# "아니 서울 거" · "부산 말고 서울"은 바꿔 담으라는 말
ASKS_ADD = re.compile(r"담|넣|추가|포함|만들|써|작성|정리|보고서로|^\s*아니|말고")


# "그거 · 이거"는 바로 앞 답 하나. "다 · 모두 · 전부"가 있으면 여럿
ONE_POINTED = re.compile(r"(그거|이거|그것|이것|저거)(?!들)")


# 바로 앞에 담은 것을 고치는 말: 새로 담으면 앞에서 담은 것은 뺀다 (바꿔 담기)
CORRECTION = re.compile(r"^\s*아니|말고")


ASKS_REMOVE = re.compile(r"빼(?!고)|지워|삭제|제거")


# '서울이랑 부산만 남겨줘': 남길 대상 ('서울', '부산')
KEEP_ONLY = re.compile(r"(?P<keep>.+?)만\s*(?:남겨|남기|놔둬|놔두)")


KEEP_SEP = re.compile(r"(?:이랑|랑|하고|과|와|및|,|·|\s)+")


MANY = re.compile(r"다\s|다$|모두|전부|둘|두\s*개|세\s*개")


STOP = {
    "보고서",
    "보고서에",
    "넣어줘",
    "넣어",
    "담아",
    "담아줘",
    "어제",
    "아까",
    "본",
    "것",
    "거",
    "그거",
    "좀",
    "그",
}


WORD = re.compile(r"[가-힣A-Za-z0-9]{2,}")


REFUSE_WHY = {
    "out_of_scope": "제공 범위(KOSIS 인구 통계) 밖이라 보고서에 넣을 수 없어요.",
    "unverified": "검증된 수치로 답한 결과만 보고서에 담을 수 있어요.",
    "numbers": "보고서의 숫자는 원자료 값 그대로만 쓸 수 있어요.",
    "causal": "통계 값이 달라진 원인은 판단하지 않아요. 관련 통계를 더 담아 비교해 볼 수 있어요.",
    "login": "보고서는 로그인한 사용자만 만들 수 있어요. 로그인한 뒤 다시 말씀해 주세요.",
    "other_talk": "보고서는 한 대화의 답으로 만들어요. 그 대화에서 [보고서]를 눌러 주세요.",
}


async def ask_stat(ctx: report_tool_context.Ctx, question: str = "") -> dict:
    if ctx.ask_stat_calls >= MAX_ASK_STAT:
        return {
            "error": f"ask_stat 은 한 요청에 {MAX_ASK_STAT}번까지입니다."
            " 지금까지 결과로 ask_user 하세요",
            "ask_stat_left": 0,
        }
    if not question.strip():
        return {"error": "question 이 비었습니다"}
    ctx.ask_stat_calls += 1
    from app.services.ask import ask_session

    try:
        res = await ask_session.handle(None, question, ctx.user_id, listed=False)
    except HcxError as e:
        if not e.is_rate_limit:
            raise
        # handle 은 호출 제한으로 못 낸 답을 429 로 알린다 (/ask 가 잠시 뒤 다시 묻게).
        # 에이전트에게는 이 질문만 못 가져온 결과다: 턴 전체를 실패로 끝내지 않는다
        wait = f" (약 {math.ceil(e.retry_after)}초 뒤)" if e.retry_after else ""
        return {
            "error": f"호출 제한으로 통계를 가져오지 못했습니다{wait}."
            " 지금까지 결과로 ask_user 하세요",
            "ask_stat_left": MAX_ASK_STAT - ctx.ask_stat_calls,
        }
    tid = res.get("turn_id")
    if tid:
        await report_tool_edits._join_talk(ctx, tid)
    out = {
        "turn_id": tid,
        "status": res.get("status"),
        "label": report_tool_context._label(res),
        "value": report_tool_context._value(res),
        "reportable": bool(res.get("reportable")),
        "answer": (res.get("answer") or "").split("\n")[0][:200],
    }
    if values := report_tool_context._values(res):
        out["values"] = values
    if tid and out["reportable"]:
        ctx.new_candidates.append(tid)
    out["ask_stat_left"] = MAX_ASK_STAT - ctx.ask_stat_calls
    return out


TOOLS = {
    "find_turns": report_tool_context.find_turns,
    "ask_stat": ask_stat,
    "add_item": report_tool_edits.add_item,
    "remove_item": report_tool_edits.remove_item,
    "reorder": report_tool_edits.reorder,
    "set_title": report_tool_edits.set_title,
    "check_compare": report_tool_edits.check_compare,
    "write_report": report_tool_edits.write_report,
    "revise_text": report_tool_edits.revise_text,
    "decline_offer": report_tool_edits.decline_offer,
}


# 이 행동을 고르면 이번 요청이 끝난다 (사용자에게 말을 돌려준다)
ENDINGS = {"finish", "ask_user", "refuse"}

_MOVED = {
    "MAX_VALUE_ROWS": "app.agent.report.report_tool_context",
    "_values": "app.agent.report.report_tool_context",
    "Ctx": "app.agent.report.report_tool_context",
    "_generate": "app.agent.report.report_tool_edits",
    "_label": "app.agent.report.report_tool_context",
    "current_report": "app.agent.report.report_tool_context",
    "describe": "app.agent.report.report_tool_context",
    "kept_words": "app.agent.report.report_tool_edits",
    "report_view": "app.agent.report.report_tool_context",
    "session_turns": "app.agent.report.report_tool_context",
    "write_report": "app.agent.report.report_tool_edits",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
