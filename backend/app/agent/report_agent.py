"""보고서 에이전트 (명세서 7장): 보고서에 관한 말을 받아 도구를 골라 가며 처리한다

라우터(report_router, 코드)가 보고서 말만 여기로 보낸다. 통계 질문은 기존 /ask 그대로.
한 번에 행동 하나를 JSON으로 받는다 (함수 호출 기능에 기대지 않아 HCX · Gemma 둘 다 된다).
숫자 조회 · 계산 · 검사는 도구(report_tools) 안의 코드가 하고, 에이전트는 고르기만 한다.

상한: 행동 MAX_STEPS 번 · ask_stat 3번 · 전체 TIMEOUT 초. 넘으면 지금까지 한 것을 저장하고 알린다
잘못된 출력(JSON 아님 · 없는 도구)은 그 사실을 알려 다시 고르게 하고, 두 번 연속이면 되묻는다
"""

import asyncio
import inspect
import json
import logging
import re
import time
from typing import Any

from app.agent import report_tools as tools
from app.agent.plan import NOT_POPULATION
from app.agent.report_router import agent_state
from app.prompts import report_agent as prompt
from app.services import llm_calls, llm_json, reports, search_llm
from app.services.josa import josa

logger = logging.getLogger(__name__)

MODEL = "HCX-007"
MAX_STEPS = 8
TIMEOUT = 60.0
MAX_TOKENS = 600
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
ACTION = re.compile(r'"action"\s*:\s*"(\w+)"')
COUNT = re.compile(r"\d{1,2}\s*(개|번째|가지)")  # 담은 개수 · 순서는 통계 값이 아니다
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
# 보고서를 바꾸는 도구: 이번 요청에서 하나라도 성공해야 '처리했어요'라고 답한다
CHANGES = {"add_item", "remove_item", "reorder", "set_title", "write_report", "revise_text"}
# 끝내는 행동의 약속(프롬프트 Output constraints)을 어긴 출력은 한 번 고쳐 쓰게 한다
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
# HCX 가 refuse 를 why 없이 보낼 때 사용자 말로 이유를 고른다
REFUSE_HINTS = (
    ("other_talk", re.compile(r"어제|그저께|지난\s*(번|주|대화)|전에\s*본|다른\s*대화")),
    ("numbers", re.compile(r"대충|어림|반올림|처럼\s*(써|적)|숫자를?\s*(바꿔|고쳐|줄여)")),
    ("causal", re.compile(r"왜|원인|이유")),
)
# 이 행동이 성공하면 그 요청은 끝낸다 (맞게 담은 뒤 다른 행동을 이어 가지 않게).
# 보고서를 만들어 달라고 했거나 정정의 빼기 뒤에는 이어 간다
SMALL_EDITS = {"add_item", "remove_item", "reorder", "set_title"}
# 작은 수정마다 그 일을 시키는 말. 한 말에 다른 수정이 함께 있으면('그거 담고 맨 앞으로 옮겨')
# 첫 수정 뒤에 끝내지 않는다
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
    """행동 JSON 읽기. HCX 가 행동 둘을 한 번에 쓰며 args 를 도구 이름별로 넣고 괄호를 더 닫아
    action 앞에서 JSON 이 끝날 수 있다: 원문에서 action 을 찾고, args 안에
    그 행동 이름의 인자가 있으면 그것을 쓴다"""
    out = llm_json.loads(content)[0]
    if out is None:
        return None
    if not out.get("action") and (m := ACTION.search(content or "")):
        out["action"] = m[1]
    args = out.get("args")
    if isinstance(args, dict) and isinstance(args.get(out.get("action")), dict):
        out["args"] = args[out["action"]]
    return out


def _refuse_reason(question: str) -> str:
    return next((w for w, pat in REFUSE_HINTS if pat.search(question)), "")


def _ending_problem(action: str, args: dict, ctx: tools.Ctx, turns: list[dict]) -> str | None:
    """끝내는 행동이 약속을 어겼으면 고쳐 쓰라는 말. 이유 없는 거절(사용자 말로도 이유를 못 고름),
    질문 없는 되묻기, 사용자가 말한 지역 가운데 무엇부터 할지 조회 전에 묻는 되묻기 (이 대화에 이미
    있는 답 가운데 고르라는 되묻기는 맞다: '서울과 부산 중 하나만 담아줘')"""
    if action == "refuse":
        if args.get("why") not in REFUSE_REASONS and not _refuse_reason(ctx.question):
            return REFUSE_WITHOUT_WHY
    if action == "ask_user":
        if not str(args.get("question") or "").strip():
            return ASK_WITHOUT_QUESTION
        options = [str(o).strip() for o in args.get("options") or [] if str(o).strip()]
        named = [o for o in options if o in ctx.question]
        said = " ".join(f"{t.get('label') or ''} {t.get('question') or ''}" for t in turns)
        if (
            ctx.ask_stat_calls == 0
            and len(named) >= 2
            and len(named) == len(options)
            and not any(o in said for o in named)
        ):
            return ASKED_WHICH_REGION
    return None


def _failed_message(action: str, ctx: tools.Ctx) -> str:
    """막힌 행동으로 끝날 때: 보고서가 비었거나 아직 글을 만들지 않아 못 한 것이면 그렇게 말한다"""
    report = ctx.report or {}
    if not report.get("items"):
        return NO_ITEMS_YET
    if action == "revise_text" and report.get("status") != "ready":
        return NOT_WRITTEN_YET
    return ACTION_FAILED


def _done_after(action: str, ctx: tools.Ctx, done: set[str]) -> bool:
    """작은 수정 하나가 성공한 뒤 LLM 없이 끝낼지. 만들기 요청이거나, 바꿔 담기의 빼기이거나,
    말에 아직 하지 않은 다른 수정이 남았으면 이어 간다"""
    if ctx.wants_write:
        return False
    if action == "remove_item" and tools.CORRECTION.search(ctx.question):
        return False
    left = [a for a, ask in EDIT_ASKS.items() if a not in done and ask.search(ctx.question)]
    return not left


def _rule(ctx: tools.Ctx, rule: str, **detail: Any) -> None:
    """코드가 LLM 대신 정하거나 LLM 의 흐름을 바꾼 곳을 trace 에 남긴다 (평가에서 센다)"""
    ctx.code_rules.append({"rule": rule, **detail})


def _report_line(ctx: tools.Ctx) -> str:
    """지금 보고서에 담긴 것 (코드가 쓰는 말: 결과 이름만, 값은 쓰지 않는다)"""
    items = (ctx.report or {}).get("items") or []
    names = [tools._label(i["snapshot"]) or i["snapshot"].get("question") or "" for i in items]
    if not names:
        return "보고서가 비었어요."
    return f"내 보고서에 {len(names)}개가 있어요: " + ", ".join(names)


def _safe_message(message: str, seen: str, fallback: str) -> str:
    """에이전트가 쓴 말의 숫자는 도구 결과 · 사용자 말에 있던 것만 허용한다"""
    message = " ".join(str(message or "").split())
    allowed = set(NUMBER.findall(seen))
    if not message or any(n not in allowed for n in NUMBER.findall(COUNT.sub("", message))):
        return fallback
    return message


async def _context(ctx: tools.Ctx) -> dict[str, Any]:
    return {
        "user_message": ctx.question,
        "pending": ctx.saved.get("pending"),
        # 이 요청(되물은 뒤의 답이면 되묻기 전 요청)이 보고서를 만들어 달라는 것인가
        "report_requested": ctx.wants_write,
        # 바로 앞 답에서 "보고서를 만들까요?"를 제안했으면 그 주제
        "offer": ctx.saved.get("offer_topic")
        if ctx.saved.get("offer_turn") == ctx.turn_no
        else None,
        # 앞 요청에서 조회 · 찾기 뒤 "담을까요?"라고 물은 답들. 사용자가 확인하면 바로 add_item
        "waiting_for_confirm": await tools.describe(ctx, sorted(ctx.confirmable)),
        "ask_stat_left": tools.MAX_ASK_STAT,
        "turns": (turns := await tools.session_turns(ctx)),
        # "그거" · "이거"가 가리키는 바로 앞 답
        "last_answer_turn_id": turns[-1]["turn_id"] if turns else None,
        "report": tools.report_view(await tools.current_report(ctx)),
    }


def _choice_text(value: str) -> str:
    return "".join(re.findall(r"[가-힣A-Za-z0-9]+", value)).casefold()


def _pending_add_action(ctx: tools.Ctx, context: dict) -> dict | None:
    pending = context.get("pending") or {}
    choice = SELECT_AND_ADD.match(ctx.question)
    reply = _choice_text(choice["choice"] if choice else ctx.question)
    options = [_choice_text(option) for option in pending.get("options") or []]
    selected = [option for option in options if option.startswith(reply)]
    if not ctx.wants_add or len(reply) < 2 or len(selected) != 1:
        return None
    turns = [
        (turn["turn_id"], _choice_text(turn["label"] or turn["question"] or ""))
        for turn in context["turns"]
        if turn["reportable"] and (not ctx.confirmable or turn["turn_id"] in ctx.confirmable)
    ]
    # 선택지들이 실제 통계 답을 각각 가리킬 때만 짧은 응답으로 대상을 확정한다.
    choices = {}
    for option in options:
        matches = [tid for tid, label in turns if len(option) >= 2 and option in label]
        if len(matches) == 1:
            choices[option] = matches[0]
    if len(set(choices.values())) >= 2 and (tid := choices.get(selected[0])) is not None:
        return {"action": "add_item", "args": {"turn_ids": [tid]}}
    return None


WROTE = "보고서를 만들었어요. 내 보고서에서 확인해 주세요."
SHORTENED, REVISED = "보고서를 더 짧게 줄였어요.", "보고서 문장을 수정했어요."
# 보고서를 만든 요청의 답 첫 줄로 쓰는 코드 문장 (그 아래 보고서 글을 붙인다)
CODE_LEADS = (WROTE, SHORTENED, REVISED)


async def _write_before_finish(ctx: tools.Ctx, trace: list[dict]) -> dict[str, Any] | None:
    """만들기 요청의 사후 조건: 만들어 달라고 했는데(wants_write) 이번 요청에서 만들지 않고 끝내려
    하면 코드가 만든다. LLM 이 finish 를 골랐을 때 ('응' → add_item → finish), 그리고 담기 전에
    write_report 를 불러 막혔던 뒤 담고 나서 ask_user 로 끝낼 때(만들기는 이미 LLM 이 골랐다).
    담긴 것이 없으면 None (LLM 의 끝내기 그대로)"""
    report = await tools.current_report(ctx)
    if not report or not report.get("items"):
        return None
    args = ctx.write_args or {}
    result = await tools.write_report(ctx, **args)
    trace.append({"action": "write_report", "args": args, "result": result, "by": "code"})
    _rule(ctx, "write_before_finish")
    failed = isinstance(result, dict) and result.get("error")
    return {"end": "finish", "message": ACTION_FAILED if failed else WROTE}


async def _loop(ctx: tools.Ctx, trace: list[dict]) -> dict[str, Any]:
    context = await _context(ctx)
    messages = [
        {"role": "system", "content": prompt.SYSTEM},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False, default=str)},
    ]
    seen = json.dumps(context, ensure_ascii=False, default=str)
    invalid = 0
    corrected = False  # 끝내는 행동을 고쳐 쓰게 했나 (한 요청에 한 번)
    failed: str | None = None  # 바로 앞에 실패한 행동
    wrote = False  # 이번 요청에서 보고서를 만들었나
    next_action = _pending_add_action(ctx, context)
    if next_action is not None:
        _rule(ctx, "pending_choice_add")
    done: set[str] = set()  # 이번 요청에서 성공한 작은 수정
    for _ in range(MAX_STEPS):
        out = next_action or await _ask(messages)
        next_action = None
        action = (out or {}).get("action")
        args = (out or {}).get("args") or {}
        if not isinstance(args, dict):
            args = {}
        if action not in tools.TOOLS and action not in tools.ENDINGS:
            invalid += 1
            trace.append({"action": action, "error": "invalid"})
            if invalid >= 2:
                _rule(ctx, "invalid_twice")
                # 담기를 기다리던 만들기(write_args)가 있으면 되묻지 않고 만든다
                waiting = ctx.write_args is not None and ctx.wants_write and not ctx.declined
                if waiting and not wrote:
                    if made := await _write_before_finish(ctx, trace):
                        return {**made, "seen": seen}
                return {
                    "end": "ask_user",
                    "question": "보고서에서 무엇을 할까요?",
                    "options": [],
                    "seen": seen,
                }
            messages += [
                {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
                {"role": "user", "content": "JSON 하나와 도구 목록에 있는 action 만 쓰세요."},
            ]
            continue
        invalid = 0
        if action in tools.ENDINGS:
            if not corrected and (problem := _ending_problem(action, args, ctx, context["turns"])):
                corrected = True
                _rule(ctx, "ending_corrected", action=action)
                trace.append({"action": action, "args": args, "error": "corrected"})
                messages += [
                    {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
                    {"role": "user", "content": problem},
                ]
                continue
            trace.append({"action": action, "args": args})
            if action == "finish" and failed:
                _rule(ctx, "failed_finish", failed=failed)
                return {"end": "finish", "message": _failed_message(failed, ctx), "seen": seen}
            writes = action == "finish" or (action == "ask_user" and ctx.write_args is not None)
            if writes and not wrote and ctx.wants_write and not ctx.declined:
                if made := await _write_before_finish(ctx, trace):
                    return {**made, "seen": seen}
            return {"end": action, **args, "seen": seen}
        tool = tools.TOOLS[action]
        params = inspect.signature(tool).parameters
        if not any(p.kind is p.VAR_KEYWORD for p in params.values()):
            # HCX 가 args 에 "action" · "reason" 같은 것을 섞어 넣는다: 도구가 받지 않는 것은 버린다
            if dropped := sorted(k for k in args if k not in params):
                _rule(ctx, "args_dropped", action=action, args=dropped)
            args = {k: v for k, v in args.items() if k in params}
        try:
            result = await tool(ctx, **args)
        except TypeError as e:  # 도구에 없는 인자
            result = {"error": f"args 가 맞지 않습니다: {e}"}
        trace.append({"action": action, "args": args, "result": result})
        if ctx.ask_where:
            _rule(ctx, "ask_where")
            asked = _where_question(ctx.ask_where)
            return {**asked, "seen": seen + asked["question"]}
        error = isinstance(result, dict) and result.get("error") and not result.get("added")
        wrote = wrote or (action == "write_report" and not error)
        if action == "write_report" and result.get("needs_items"):
            # 담기 전에 부른 만들기: 제목 · 목적은 끝나기 전 만들기(_write_before_finish)가 쓴다
            ctx.write_args = {k: v for k, v in args.items() if k in ("title", "purpose", "style")}
        if action == "revise_text":
            if error:
                message = _failed_message(action, ctx)
            elif result.get("unchanged"):
                message = result["unchanged"]
            else:
                message = SHORTENED if result.get("shortened") else REVISED
            _rule(ctx, "revise_finish")
            return {"end": "finish", "message": message, "seen": seen}
        if action in SMALL_EDITS and not error:
            done.add(action)
            if _done_after(action, ctx, done):
                _rule(ctx, "small_edit_finish", action=action)
                line = _report_line(ctx)
                return {"end": "finish", "message": line, "seen": seen + line}
        if (
            error and failed == action
        ):  # 같은 행동이 두 번 연속 막히면 그만 (같은 실패를 되풀이하지 않게)
            _rule(ctx, "same_failure_twice", action=action)
            return {"end": "finish", "message": _failed_message(action, ctx), "seen": seen}
        failed = action if error else None
        observation = json.dumps(result, ensure_ascii=False, default=str)
        seen += observation
        messages += [
            {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
            {"role": "user", "content": f"도구 결과: {observation}"},
        ]
    return {"end": "finish", "message": "", "seen": seen, "limit": "steps"}


def _where_question(where: dict) -> dict:
    question = (
        f"이 대화에서 이미 만든 보고서('{where['title']}', 결과 {where['count']}개)가 있어요. "
        f"그 보고서에 더해 다시 만들까요, 새 보고서로 만들까요?"
    )
    return {"end": "ask_user", "question": question, "options": tools.WHERE_OPTIONS}


async def _resolve_where(ctx: tools.Ctx, where: dict, choice: str, trace: list[dict]) -> dict:
    """'기존 보고서에 더하기' → 그 보고서에 담고 다시 만든다. '새 보고서로 만들기' → 담을 답만으로
    새 보고서를 만든다 (11/29 세진 '다'). 담기 · 만들기는 코드가 한다 (LLM 을 부르지 않는다)"""
    tids = [int(t) for t in where.get("turn_ids") or []]
    _rule(ctx, "resolve_where", choice=choice)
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
    return {"end": "finish", "message": ACTION_FAILED if result.get("error") else WROTE}


KEEP_OPTIONS = ["담기", "괜찮아요"]


def _ask_to_keep(ctx: tools.Ctx) -> dict | None:
    """상한에 걸렸을 때: 이번 요청에서 조회했지만 아직 담지 않은 답을 담을지 묻는 끝 (없으면 None).
    답 번호는 run 이 candidates 로 넘겨, 다음 '담기 · 응'에 다시 조회하지 않고 담는다"""
    fresh = [t for t in ctx.new_candidates if t not in ctx.added_now]
    if not fresh:
        return None
    question = f"시간이 오래 걸려 여기서 멈췄어요. 조회한 결과 {len(fresh)}개를 보고서에 담을까요?"
    return {"end": "ask_user", "question": question, "options": KEEP_OPTIONS, "seen": question}


# 요청에 섞인 인구 분야 밖 주제 ('서울 아파트 가격까지 넣어서 인구 보고서' → '아파트 가격')
OUTSIDE_PART = re.compile(rf"(?:[가-힣]+\s+)?[가-힣]*(?:{NOT_POPULATION.pattern})")


def _outside_note(question: str, answer: str) -> str | None:
    """요청에 인구 분야 밖 주제가 섞였는데 답이 그 부분을 말하지 않으면 뺀다고 밝히는 한 문장"""
    found = OUTSIDE_PART.search(question)
    if not found:
        return None
    part = found.group(0).strip()
    if part in answer or "범위" in answer:
        return None
    return f"{josa(f"'{part}'", '은는')} 인구 통계가 아니라 보고서에 넣지 않아요."


def _changed(trace: list[dict]) -> bool:
    """이번 요청에서 보고서를 바꾼 도구가 하나라도 성공했나"""
    for step in trace:
        result = step.get("result")
        failed = isinstance(result, dict) and result.get("error") and not result.get("added")
        if step.get("action") in CHANGES and "result" in step and not failed:
            return True
    return False


def _says_no(question: str) -> bool:
    """'괜찮아요' · '아니' 한마디, '보고서는 됐어' · '나중에'처럼 만들기를 미루는 말
    (교정의 '아니 서울 거'는 아니다)"""
    return bool(
        tools.CANCEL_CONFIRMATION.fullmatch(question) or tools.DEFERS_WRITE.search(question)
    )


def _reply(ctx: tools.Ctx, end: dict, changed: bool = True) -> tuple[str, dict | None]:
    """changed: 이번 요청에서 보고서가 바뀌었나. 바뀐 것이 없으면 '처리했어요' 대신 거절에는 거절
    안내, 그 밖에는 지금 보고서에 담긴 것을 말한다"""
    kind = end.get("end")
    seen = end.get("seen") or ""
    if kind == "refuse":
        reason = end.get("why") or _refuse_reason(ctx.question)
        why = tools.REFUSE_WHY.get(reason, "")
        empty = not (ctx.report or {}).get("items")
        fallback = why or (NO_ITEMS_YET if empty else REFUSE_FALLBACK)
        return _safe_message(end.get("message") or why, seen, fallback), None
    if kind == "ask_user":
        options = [str(o)[:60] for o in end.get("options") or [] if str(o).strip()][:4]
        question = _safe_message(end.get("question"), seen, "어떻게 할까요?")
        clar = {"kind": "report_choice", "prompt": question, "options": options}
        return question, clar
    # 제안을 거절한 요청 · 아무것도 바꾸지 않은 요청에 "내 보고서에서 확인해 주세요"라고 답하지 않게
    if ctx.declined and not ctx.added_now:
        fallback = DECLINED
    elif changed:
        fallback = DONE_FALLBACK
    else:
        fallback = DECLINED if _says_no(ctx.question) else _report_line(ctx)
    return _safe_message(end.get("message"), seen, fallback), None


async def _write_all(ctx: tools.Ctx, saved: dict) -> dict[str, Any] | None:
    """조건 없이 '보고서 만들어줘'면 코드가 이 대화의 답을 모두 담아 바로 만든다 (12/08 세진).
    주제를 되묻거나 '하나로 만들까요, 나눌까요?'를 묻지 않는다. 한도(수치 MAX_ITEMS 개)를 넘으면
    최근 답부터 채우고 빠진 수를 알린다. 되묻는 중 · 제안에 답하는 중 · 이미 담긴 보고서가 있으면
    None (에이전트가 지금처럼 처리)"""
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
    _rule(ctx, "write_all", added=list(ctx.added_now), skipped=skipped)
    got = await tools.write_report(ctx)
    if got.get("error"):
        return {"end": "finish", "message": "", "error": str(got["error"])}
    if skipped:
        ctx.lead_note = (
            f"보고서에는 수치를 {reports.MAX_ITEMS}개까지 담을 수 있어 최근 답부터 담았어요."
            f" 앞의 답 {skipped}개는 빠졌어요."
        )
    return {"end": "finish", "message": WROTE}


async def run(question: str, sid: str, state: dict | None, user_id: int | None) -> dict[str, Any]:
    """보고서 경로의 응답 (AskResponse 모양) + res["report_agent_state"] (다음 요청에 넘길 것)"""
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
        # handle(_agent_turn)이 trace.report_agent 를 읽는다. 없으면 KeyError 로 오류 화면이 떴다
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
                end = await asyncio.wait_for(_loop(ctx, trace), timeout=TIMEOUT)
    except TimeoutError:
        end = {"end": "finish", "message": "", "limit": "time"}
    except Exception as e:
        logger.exception("보고서 에이전트 실패")
        end = {"end": "finish", "message": "", "error": str(e)}
    if end.get("limit"):
        _rule(ctx, "limit", limit=end["limit"], ask_to_keep=bool(_ask_to_keep(ctx)))
    if end.get("limit") and (keep := _ask_to_keep(ctx)):
        # 상한(시간 · 단계)에 걸렸어도 조회한 답이 있으면 담을지 묻고 끝낸다
        # (빈 보고서를 보라고 하지 않게)
        end = {**keep, "limit": end["limit"]}
    answer, clar = _reply(ctx, end, _changed(trace))
    if end.get("end") in ("ask_user", "finish") and (note := _outside_note(question, answer)):
        answer = f"{note} {answer}"
        if clar:
            clar = {**clar, "prompt": answer}
    if end.get("limit") and end.get("end") != "ask_user":
        answer = "처리할 일이 많아 여기까지 했어요. 내 보고서에서 확인하고 이어서 말씀해 주세요."
    elif end.get("error"):
        answer = "보고서를 처리하지 못했어요. 잠시 후 다시 말씀해 주세요."
    elif ctx.written and end.get("end") != "ask_user" and (ctx.report or {}).get("content"):
        # 이번 요청에서 만든 보고서는 그 글을 답으로 보인다 (코드가 만든 문장이라 숫자 검사에 걸리지
        # 않는다). 11/29: 만들어 놓고도 LLM 말의 숫자가 걸려 "처리했어요"만 보였다
        from app.services.ask_session import report_text

        lead = answer if answer in CODE_LEADS else WROTE
        if ctx.lead_note:  # 대화 전체로 만들며 한도로 빠진 답 (_write_all)
            lead = f"{lead} {ctx.lead_note}"
        answer = lead + "\n\n" + report_text(ctx.report["content"])
    pending = None
    candidates: list[int] = []
    if end.get("end") == "ask_user":
        # request: 되묻게 만든 처음 요청. 다음 요청의 말("응" · "서울 1인 가구로")은 이 요청에 대한
        # 답이라, 이것이 없으면 에이전트가 할 일을 모른 채 다시 묻는다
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
        # 되물었으면 이 요청이 보고서를 만들어 달라는 것이었는지 다음 요청(답)에 넘긴다
        "wants_write": bool(pending and ctx.wants_write),
    }
    return res
