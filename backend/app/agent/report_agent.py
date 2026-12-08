from __future__ import annotations

import asyncio
import logging
import re
import time
from importlib import import_module
from typing import Any

from app.agent import report_tools as tools  # noqa: F401
from app.agent.plan import NOT_POPULATION
from app.agent.report import report_agent_loop, report_agent_results
from app.agent.report_router import agent_state
from app.services.llm import llm_calls, llm_json, search_llm
from app.services.reporting import reports

logger = logging.getLogger(__name__)


MODEL = "HCX-007"


MAX_STEPS = 8


TIMEOUT = 60.0


MAX_TOKENS = 600


NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


ACTION = re.compile(r'"action"\s*:\s*"(\w+)"')


COUNT = re.compile(r"\d{1,2}\s*(개|번째|가지)")


SELECT_AND_ADD = re.compile(
    r"^\s*(?P<choice>[가-힣A-Za-z0-9\s]+?)\s*(?:것|거|통계|결과|항목)?\s*(?:만|을|를|은|는)?\s*"
    r"(?:담아|담고|넣어|넣고|추가해|추가하고|포함해|포함하고)\s*(?:줘(?:요)?|주세요)?"
    r"(?=\s*(?:[.!?,]|보고서|리포트|레포트|그리고|$))"
)


DONE_FALLBACK = "요청한 내용을 처리했어요. 내 보고서에서 확인해 주세요."


ACTION_FAILED = "요청한 보고서 작업을 완료하지 못했어요."


DECLINED = "알겠어요. 보고서는 만들지 않을게요."


REFUSE_FALLBACK = "그 요청은 보고서에서 할 수 없어요."


NO_ITEMS_YET = "아직 보고서에 담긴 결과가 없어요. 담을 통계를 먼저 말씀해 주세요."


NOT_WRITTEN_YET = (
    "아직 만든 보고서 글이 없어 고칠 수 없어요. 먼저 보고서를 만들어 달라고 말씀해 주세요."
)


CHANGES = {"add_item", "remove_item", "reorder", "set_title", "write_report", "revise_text"}


REFUSE_REASONS = set(tools.REFUSE_WHY) - {"login"}


REFUSE_WITHOUT_WHY = (
    "refuse 는 why 가 out_of_scope · unverified · numbers · causal · other_talk 중 하나일 때만 "
    "씁니다. 요청에 인구 통계가 아닌 부분(예: 아파트 가격)이 섞였으면 그 부분만 빼고 인구 부분을 "
    "절차대로 진행하고, 메시지에 뺀 것을 밝히세요. 보고서가 아직 없어 할 수 없는 요청"
    "(짧게 · 빼기 · 남기기)이면 ask_user 로 보고서를 먼저 만들지 물으세요. "
    "JSON 하나로 다시 고르세요."
)


ASK_WITHOUT_QUESTION = "ask_user 에는 question 을 꼭 쓰세요. JSON 하나로 다시 고르세요."


ASKED_WHICH_REGION = (
    "사용자가 이미 말한 지역들 가운데 어느 것부터 할지 묻지 마세요. 말한 지역을 모두 한 ask_stat "
    '질문에 넣어 먼저 조회하세요 (예: "2025년 서울 부산 대구 1인 가구 수 비교"). '
    "JSON 하나로 다시 고르세요."
)


REFUSE_HINTS = (
    ("other_talk", re.compile(r"어제|그저께|지난\s*(번|주|대화)|전에\s*본|다른\s*대화")),
    ("numbers", re.compile(r"대충|어림|반올림|처럼\s*(써|적)|숫자를?\s*(바꿔|고쳐|줄여)")),
    ("causal", re.compile(r"왜|원인|이유")),
)


SMALL_EDITS = {"add_item", "remove_item", "reorder", "set_title"}


EDIT_ASKS = {
    "add_item": re.compile(r"담|넣|추가|포함"),
    "remove_item": tools.ASKS_REMOVE,
    "reorder": re.compile(
        r"순서|맨\s*(?:앞|뒤|위|아래|처음|끝)|(?:앞|뒤|위|아래)\s*(?:으로|로)\s*(?:옮|보내|올리|내리)"
        r"|(?:\d+|첫|두|세|네|마지막)\s*번째로"
    ),
    "set_title": re.compile(r"제목|목적"),
}


@llm_calls.staged("report_agent")
async def _ask(messages: list[dict]) -> dict | None:
    result, _ = await search_llm.report_chat(
        MODEL,
        messages,
        thinking={"effort": "none"},
        maxCompletionTokens=MAX_TOKENS,
        temperature=0,
    )
    return read_action(result.content)


def read_action(content: str | None) -> dict | None:
    """행동 JSON 읽기.

    HCX 가 행동 둘을 한 번에 쓰며 args 를 도구 이름별로 넣고 괄호를 더 닫아 action 앞에서 JSON 이
    끝날 수 있다: 원문에서 action 을 찾고, args 안에 그 행동 이름의 인자가 있으면 그것을 쓴다.
    """
    out = llm_json.loads(content)[0]
    if out is None:
        return None
    if not out.get("action") and (m := ACTION.search(content or "")):
        out["action"] = m[1]
    args = out.get("args")
    if isinstance(args, dict) and isinstance(args.get(out.get("action")), dict):
        out["args"] = args[out["action"]]
    return out


def _where_question(where: dict) -> dict:
    question = (
        f"이 대화에서 이미 만든 보고서('{where['title']}', 결과 {where['count']}개)가 있어요. "
        f"그 보고서에 더해 다시 만들까요, 새 보고서로 만들까요?"
    )
    return {"end": "ask_user", "question": question, "options": tools.WHERE_OPTIONS}


async def _resolve_where(ctx: tools.Ctx, where: dict, choice: str, trace: list[dict]) -> dict:
    """기존 보고서에 더할지 새로 만들지 고른 답을 처리한다.

    LLM을 부르지 않고 코드가 담고 만든다.

    Args:
        ctx: 이번 요청의 도구 상태.
        where: 되물을 때 저장한 보고서와 담을 답.
        choice: existing이면 기존 보고서에 담아 다시 만들고, new면 담을 답만으로 새로 만든다.
        trace: 처리 기록을 담을 dict.

    Returns:
        처리 결과.
    """
    tids = [int(t) for t in where.get("turn_ids") or []]
    report_agent_results._rule(ctx, "resolve_where", choice=choice)
    try:
        if choice == "existing":
            for tid in tids:
                ctx.report = await reports.add_item(ctx.user_id, int(where["report_id"]), tid)
            report_id = int(where["report_id"])
        else:
            made = await reports.create(ctx.user_id, turn_ids=tids, session_id=ctx.sid)
            report_id = made["id"]
        ctx.added_now.extend(tids)
        trace.append(
            {"action": "add_item", "args": {"turn_ids": tids, "where": choice}, "by": "code"}
        )
        result = await tools._generate(ctx, report_id, None)
    except reports.ReportError as e:
        result = {"error": e.message}
    trace.append({"action": "write_report", "args": {}, "result": result, "by": "code"})
    return {
        "end": "finish",
        "message": ACTION_FAILED if result.get("error") else report_agent_loop.WROTE,
    }


KEEP_OPTIONS = ["담기", "괜찮아요"]


def _ask_to_keep(ctx: tools.Ctx) -> dict | None:
    """상한에 걸렸을 때: 이번 요청에서 조회했지만 아직 담지 않은 답을 담을지 묻는 끝 (없으면 None).

    답 번호는 run 이 candidates 로 넘겨, 다음 '담기 · 응'에 다시 조회하지 않고 담는다.
    """
    fresh = [t for t in ctx.new_candidates if t not in ctx.added_now]
    if not fresh:
        return None
    question = f"시간이 오래 걸려 여기서 멈췄어요. 조회한 결과 {len(fresh)}개를 보고서에 담을까요?"
    return {"end": "ask_user", "question": question, "options": KEEP_OPTIONS, "seen": question}


OUTSIDE_PART = re.compile(rf"(?:[가-힣]+\s+)?[가-힣]*(?:{NOT_POPULATION.pattern})")


async def _write_all(ctx: tools.Ctx, saved: dict) -> dict[str, Any] | None:
    """조건 없이 '보고서 만들어줘'면 코드가 이 대화의 답을 모두 담아 바로 만든다 (12/08 세진).

    주제를 되묻거나 '하나로 만들까요, 나눌까요?'를 묻지 않는다. 한도(수치 MAX_ITEMS 개)를 넘으면
    최근 답부터 채우고 빠진 수를 알린다. 되묻는 중 · 제안에 답하는 중 · 이미 담긴 보고서가 있으면
    None (에이전트가 지금처럼 처리).
    """
    if saved.get("pending") or not ctx.wants_write or ctx.declined:
        return None
    if not tools.bare_write(ctx.question):
        return None
    if saved.get("offer_topic") and saved.get("offer_turn") == ctx.turn_no:
        return None
    current = await tools.current_report(ctx)
    if current is not None and current.get("items"):
        return None
    turns = await tools.reportable_turns(ctx)
    if not turns:
        return None
    picked, used = [], 0
    for tid, size in reversed(turns):  # 최근 답부터 한도까지
        if used + size > reports.MAX_ITEMS:
            continue
        picked.append(tid)
        used += size
    picked.reverse()  # 담는 순서는 대화 순서대로
    for tid in picked:
        try:
            current = await tools.current_report(ctx)
            if current is not None:
                ctx.report = await reports.add_item(ctx.user_id, current["id"], tid)
            else:
                ctx.report = await reports.add_to_draft(ctx.user_id, tid, ctx.sid)
            ctx.added_now.append(tid)
        except reports.ReportError as e:
            logger.warning("대화 전체 보고서: %s 담기 실패 — %s", tid, e.message)
    if not ctx.added_now:
        return None
    skipped = len(turns) - len(ctx.added_now)
    report_agent_results._rule(ctx, "write_all", added=list(ctx.added_now), skipped=skipped)
    got = await tools.write_report(ctx)
    if got.get("error"):
        return {"end": "finish", "message": "", "error": str(got["error"])}
    if skipped:
        ctx.lead_note = (
            f"보고서에는 수치를 {reports.MAX_ITEMS}개까지 담을 수 있어 최근 답부터 담았어요."
            f" 앞의 답 {skipped}개는 빠졌어요."
        )
    return {"end": "finish", "message": report_agent_loop.WROTE}


async def run(question: str, sid: str, state: dict | None, user_id: int | None) -> dict[str, Any]:
    """보고서 경로의 응답 (AskResponse 모양) + res["report_agent_state"] (다음 요청에 넘길 것)."""
    saved = agent_state(state)
    base = {
        "status": "report",
        "request_type": "report",
        "parsed": {},
        "result": {},
        "sources": [],
        "question": question,
    }
    if user_id is None:
        return {
            **base,
            "answer": tools.REFUSE_WHY["login"],
            "trace": {"report_agent": {"steps": [], "end": "login"}},
            "report_agent_state": {},
        }
    ctx = tools.Ctx(sid, user_id, question, saved, (state or {}).get("turn_no"))
    trace: list[dict] = []
    started = time.monotonic()
    where = (saved.get("pending") or {}).get("where")
    choice = tools.where_choice(question) if where else None
    try:
        if where and choice:
            end = await asyncio.wait_for(_resolve_where(ctx, where, choice, trace), timeout=TIMEOUT)
        else:
            end = await asyncio.wait_for(_write_all(ctx, saved), timeout=TIMEOUT)
            if end is None:
                end = await asyncio.wait_for(report_agent_loop._loop(ctx, trace), timeout=TIMEOUT)
    except TimeoutError:
        end = {"end": "finish", "message": "", "limit": "time"}
    except Exception as e:
        logger.exception("보고서 에이전트 실패")
        end = {"end": "finish", "message": "", "error": str(e)}
    if end.get("limit"):
        report_agent_results._rule(
            ctx, "limit", limit=end["limit"], ask_to_keep=bool(_ask_to_keep(ctx))
        )
    if end.get("limit") and (keep := _ask_to_keep(ctx)):
        end = {**keep, "limit": end["limit"]}
    answer, clar = report_agent_results._reply(ctx, end, report_agent_results._changed(trace))
    if end.get("end") in ("ask_user", "finish") and (
        note := report_agent_results._outside_note(question, answer)
    ):
        answer = f"{note} {answer}"
        if clar:
            clar = {**clar, "prompt": answer}
    if end.get("limit") and end.get("end") != "ask_user":
        answer = "처리할 일이 많아 여기까지 했어요. 내 보고서에서 확인하고 이어서 말씀해 주세요."
    elif end.get("error"):
        answer = "보고서를 처리하지 못했어요. 잠시 후 다시 말씀해 주세요."
    elif ctx.written and end.get("end") != "ask_user" and (ctx.report or {}).get("content"):
        from app.services.ask.ask_session import report_text

        lead = answer if answer in report_agent_loop.CODE_LEADS else report_agent_loop.WROTE
        if ctx.lead_note:  # 대화 전체로 만들며 한도로 빠진 답 (_write_all)
            lead = f"{lead} {ctx.lead_note}"
        answer = lead + "\n\n" + report_text(ctx.report["content"])
    pending = None
    candidates: list[int] = []
    if end.get("end") == "ask_user":
        first = (saved.get("pending") or {}).get("request") or question
        pending = {
            "request": first,
            "question": answer,
            "options": (clar or {}).get("options") or [],
            **({"where": ctx.ask_where} if ctx.ask_where else {}),
        }
        candidates = sorted(set(ctx.new_candidates) | ctx.confirmable)
    report = ctx.report
    remaining = {item["turn_id"] for item in (report or {}).get("items") or []}
    last_added = ctx.added_now or [tid for tid in ctx.previous_items if tid in remaining]
    res = {
        **base,
        "answer": answer,
        "clarification": clar,
        "report": report,
        "trace": {
            "report_agent": {
                "steps": trace,
                "end": end.get("end"),
                "limit": end.get("limit"),
                "code_rules": ctx.code_rules,
                "ms": round((time.monotonic() - started) * 1000),
            }
        },
    }
    res["report_agent_state"] = {
        "pending": pending,
        "candidates": candidates,
        "declined": bool(saved.get("declined") or ctx.declined),
        "report_id": (report or {}).get("id") or saved.get("report_id"),
        "last_added": last_added,
        "wants_write": bool(pending and ctx.wants_write),
    }
    return res


_MOVED = {
    "WROTE": "app.agent.report.report_agent_loop",
    "_changed": "app.agent.report.report_agent_results",
    "_outside_note": "app.agent.report.report_agent_results",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
