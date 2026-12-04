"""보고서 도구의 호출 순서와 종료 조건을 처리한다."""

from __future__ import annotations

import inspect
import json
from typing import Any

from app.agent import report_agent
from app.agent import report_tools as tools
from app.agent.report import report_agent_results
from app.prompts import report_agent as prompt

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
    report_agent_results._rule(ctx, "write_before_finish")
    failed = isinstance(result, dict) and result.get("error")
    return {"end": "finish", "message": report_agent.ACTION_FAILED if failed else WROTE}


async def _loop(ctx: tools.Ctx, trace: list[dict]) -> dict[str, Any]:
    context = await report_agent_results._context(ctx)
    messages = [
        {"role": "system", "content": prompt.SYSTEM},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False, default=str)},
    ]
    seen = json.dumps(context, ensure_ascii=False, default=str)
    invalid = 0
    corrected = False  # 끝내는 행동을 고쳐 쓰게 했나 (한 요청에 한 번)
    failed: str | None = None  # 바로 앞에 실패한 행동
    wrote = False  # 이번 요청에서 보고서를 만들었나
    next_action = report_agent_results._pending_add_action(ctx, context)
    if next_action is not None:
        report_agent_results._rule(ctx, "pending_choice_add")
    done: set[str] = set()  # 이번 요청에서 성공한 작은 수정
    for _ in range(report_agent.MAX_STEPS):
        out = next_action or await report_agent._ask(messages)
        next_action = None
        action = (out or {}).get("action")
        args = (out or {}).get("args") or {}
        if not isinstance(args, dict):
            args = {}
        if action not in tools.TOOLS and action not in tools.ENDINGS:
            invalid += 1
            trace.append({"action": action, "error": "invalid"})
            if invalid >= 2:
                report_agent_results._rule(ctx, "invalid_twice")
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
            if not corrected and (
                problem := report_agent_results._ending_problem(action, args, ctx, context["turns"])
            ):
                corrected = True
                report_agent_results._rule(ctx, "ending_corrected", action=action)
                trace.append({"action": action, "args": args, "error": "corrected"})
                messages += [
                    {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
                    {"role": "user", "content": problem},
                ]
                continue
            trace.append({"action": action, "args": args})
            if action == "finish" and failed:
                report_agent_results._rule(ctx, "failed_finish", failed=failed)
                return {
                    "end": "finish",
                    "message": report_agent_results._failed_message(failed, ctx),
                    "seen": seen,
                }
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
                report_agent_results._rule(ctx, "args_dropped", action=action, args=dropped)
            args = {k: v for k, v in args.items() if k in params}
        try:
            result = await tool(ctx, **args)
        except TypeError as e:  # 도구에 없는 인자
            result = {"error": f"args 가 맞지 않습니다: {e}"}
        trace.append({"action": action, "args": args, "result": result})
        if ctx.ask_where:
            report_agent_results._rule(ctx, "ask_where")
            asked = report_agent._where_question(ctx.ask_where)
            return {**asked, "seen": seen + asked["question"]}
        error = isinstance(result, dict) and result.get("error") and not result.get("added")
        wrote = wrote or (action == "write_report" and not error)
        if action == "write_report" and result.get("needs_items"):
            # 담기 전에 부른 만들기: 제목 · 목적은 끝나기 전 만들기(_write_before_finish)가 쓴다
            ctx.write_args = {k: v for k, v in args.items() if k in ("title", "purpose", "style")}
        if action == "revise_text":
            if error:
                message = report_agent_results._failed_message(action, ctx)
            elif result.get("unchanged"):
                message = result["unchanged"]
            else:
                message = SHORTENED if result.get("shortened") else REVISED
            report_agent_results._rule(ctx, "revise_finish")
            return {"end": "finish", "message": message, "seen": seen}
        if action in report_agent.SMALL_EDITS and not error:
            done.add(action)
            if report_agent_results._done_after(action, ctx, done):
                report_agent_results._rule(ctx, "small_edit_finish", action=action)
                line = report_agent_results._report_line(ctx)
                return {"end": "finish", "message": line, "seen": seen + line}
        if (
            error and failed == action
        ):  # 같은 행동이 두 번 연속 막히면 그만 (같은 실패를 되풀이하지 않게)
            report_agent_results._rule(ctx, "same_failure_twice", action=action)
            return {
                "end": "finish",
                "message": report_agent_results._failed_message(action, ctx),
                "seen": seen,
            }
        failed = action if error else None
        observation = json.dumps(result, ensure_ascii=False, default=str)
        seen += observation
        messages += [
            {"role": "assistant", "content": json.dumps(out, ensure_ascii=False)},
            {"role": "user", "content": f"도구 결과: {observation}"},
        ]
    return {"end": "finish", "message": "", "seen": seen, "limit": "steps"}
