"""초안의 항목과 문장을 편집하고 보고서를 생성한다."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app.agent.report import report_tool_context
from app.services.reporting import report_compare, reports
from app.services.reporting.reports import ReportError


async def _join_talk(ctx: report_tool_context.Ctx, turn_id: int) -> None:
    """따로 조회한 답을 이 대화의 답으로 옮긴다. 보고서는 한 대화의 답만 담으므로
    옮기지 않으면 담을 수 없다. 대화를 다시 열면 이 질문 · 답도 대화 안에 보인다"""
    from app.core.db import engine

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "update app.chat_turns set session_id = :sid, turn_no = :no"
                " where id = :tid and user_id = :uid"
            ),
            {"sid": ctx.sid, "no": ctx.turn_no or 0, "tid": turn_id, "uid": ctx.user_id},
        )


async def add_item(ctx: report_tool_context.Ctx, turn_ids: list[int] | None = None) -> dict:
    from app.agent import report_tools

    if not ctx.wants_add or ctx.declined:
        return {"error": "사용자가 담아 달라고 하지 않았습니다. 요청한 일만 하고 finish 하세요"}
    turns = await report_tool_context.session_turns(ctx)
    problems = []
    turn_ids = list(dict.fromkeys(turn_ids or []))
    pointed = (
        not ctx.corrects_add
        and report_tools.ONE_POINTED.search(ctx.question)
        and not report_tools.MANY.search(ctx.question)
    )
    if not turn_ids:
        # 빈 add_item 이 {"added": []}로 끝나면 LLM 은 담을 답이 없다고 읽고 새로 조회한다.
        # "그거 · 이거"면 바로 앞 답이고, 아니면 고르라고 알린다
        if pointed and turns:
            turn_ids = [turns[-1]["turn_id"]]
        else:
            return {"error": "turn_ids 가 비었습니다. turns 에서 담을 turn_id 를 골라 넣으세요"}
    if pointed and turns:
        last = turns[-1]["turn_id"]
        if len(turn_ids) > 1 or (turn_ids and turn_ids[0] != last and not ctx.confirmable):
            problems.append(f"'그거 · 이거'는 바로 앞 답({last}) 하나입니다")
            turn_ids = [last] if last in turn_ids else []
    valid = []
    for tid in turn_ids:
        if tid in ctx.previous_items:
            continue
        if tid in ctx.new_candidates or (tid not in ctx.session_ids and tid not in ctx.confirmable):
            problems.append(
                f"{tid}: 사용자 확인 전에는 담을 수 없습니다 (ask_user 로 먼저 물으세요)"
            )
            continue
        valid.append(tid)
    if ctx.previous_items:
        if problems or not valid:
            return {"error": problems or "바꿔 담을 새 결과를 먼저 골라 주세요"}
        report = await report_tool_context.current_report(ctx)
        if report and any(item["turn_id"] in ctx.previous_items for item in report["items"]):
            try:
                ctx.report, replaced = await reports.replace_items(
                    ctx.user_id, report["id"], ctx.previous_items, valid
                )
            except ReportError as e:
                return {"error": e.message}
            ctx.added_now.extend(valid)
            return {
                "added": valid,
                "report": report_tool_context.report_view(ctx.report),
                "removed_as_correction": replaced,
            }
    current = await report_tool_context.current_report(ctx) if valid else None
    if current is not None and current["status"] == "ready":
        # 이미 만든 보고서: 더하면 그 보고서가 초안으로 돌아간다. 기존에 더할지 새 보고서로 만들지
        # 사용자에게 묻는다 (11/29 세진 '다'). 묻기 · 고른 뒤 담기 · 만들기는 코드가 한다
        ctx.ask_where = {
            "turn_ids": valid,
            "report_id": current["id"],
            "title": current["title"],
            "count": len(current["items"]),
        }
        return {"waiting": "이미 만든 보고서가 있어 코드가 사용자에게 물었습니다. finish 하세요"}
    done = []
    for tid in valid:
        try:
            # 이 대화에 보고서가 있으면 그 보고서에 담는다 (만든 보고서도). 빼기 · 순서 · 제목처럼
            # current_report 를 쓴다: 새 초안을 따로 만들면 다음 '다시 만들어줘'가 새 항목만 담는다
            current = await report_tool_context.current_report(ctx)
            if current is not None:
                ctx.report = await reports.add_item(ctx.user_id, current["id"], tid)
            else:
                ctx.report = await reports.add_to_draft(ctx.user_id, tid, ctx.sid)
            done.append(tid)
            ctx.added_now.append(tid)
        except ReportError as e:
            problems.append(f"{tid}: {e.message}")
    out: dict[str, Any] = {"added": done, "report": report_tool_context.report_view(ctx.report)}
    if problems:
        out["error"] = problems
    return out


def kept_words(question: str) -> list[str]:
    """'~만 남겨'로 남기라고 한 대상 낱말 (두 글자 이상)"""
    from app.agent import report_tools

    said = report_tools.KEEP_ONLY.search(question)
    return [w for w in report_tools.KEEP_SEP.split(said["keep"]) if len(w) >= 2] if said else []


async def remove_item(ctx: report_tool_context.Ctx, turn_ids: list[int] | None = None) -> dict:
    from app.agent import report_tools

    if ctx.previous_items and not report_tools.ASKS_REMOVE.search(ctx.question):
        return {"error": "바꿔 담을 새 결과를 add_item으로 먼저 골라 주세요"}
    report = await report_tool_context.current_report(ctx)
    if not report:
        return {"error": "보고서가 없습니다"}
    if keep := kept_words(ctx.question):
        # 남기라고 한 대상이 든 결과는 지우지 않는다. 결과 하나에 여러 지역이 함께 들어 있으면
        # 일부만 남길 수 없다 (결과를 통째로 지우면 남기라던 것까지 사라진다)
        labels = {
            i["turn_id"]: report_tool_context._label(i["snapshot"]) or ""
            for i in report.get("items") or []
        }
        held = [t for t in turn_ids or [] if any(w in labels.get(t, "") for w in keep)]
        if held:
            return {
                "error": f"지우려는 결과에 남길 대상({' · '.join(keep)})이 함께 들어 있어 지울 수 "
                "없습니다. 결과 하나 안의 일부만 남길 수는 없으니, ask_user 로 남길 대상만 다시 "
                "조회할지 물으세요"
            }
    for tid in turn_ids or []:
        report = await reports.remove_item(ctx.user_id, report["id"], tid)
    ctx.report = report
    return {"report": report_tool_context.report_view(report)}


async def reorder(ctx: report_tool_context.Ctx, turn_ids: list[int] | None = None) -> dict:
    report = await report_tool_context.current_report(ctx)
    if not report:
        return {"error": "보고서가 없습니다"}
    try:
        ctx.report = await reports.update(ctx.user_id, report["id"], order=list(turn_ids or []))
    except ReportError as e:
        return {"error": e.message}
    return {"report": report_tool_context.report_view(ctx.report)}


async def set_title(
    ctx: report_tool_context.Ctx, title: str | None = None, purpose: str | None = None
) -> dict:
    report = await report_tool_context.current_report(ctx)
    if not report:
        return {"error": "보고서가 없습니다"}
    ctx.report = await reports.update(ctx.user_id, report["id"], title=title, purpose=purpose)
    return {"report": report_tool_context.report_view(ctx.report)}


async def check_compare(ctx: report_tool_context.Ctx) -> dict:
    report = await report_tool_context.current_report(ctx)
    if not report or not report["items"]:
        return {"error": "담긴 결과가 없습니다"}
    items = report_compare.items_of(report["items"])
    cmp = report_compare.compare(items)
    ids = {it["id"]: it["turn_id"] for it in items}
    return {
        "not_comparable": [
            {"turn_ids": [ids[p] for p in x["pair"]], "why": x["why"]}
            for x in cmp["not_comparable"]
        ],
        "trend_ok": cmp["trend_ok"],
    }


async def write_report(
    ctx: report_tool_context.Ctx,
    title: str | None = None,
    purpose: str | None = None,
    style: str | None = None,
) -> dict:
    if not ctx.wants_write or ctx.declined:
        return {
            "error": "사용자가 보고서를 만들어 달라고 하지 않았습니다."
            " 요청한 일만 하고 finish 하세요"
        }
    report = await report_tool_context.current_report(ctx)
    if not report or not report["items"]:
        return {"error": "담긴 결과가 없습니다. 먼저 add_item 으로 담으세요", "needs_items": True}
    if title or purpose:
        report = await reports.update(ctx.user_id, report["id"], title=title, purpose=purpose)
    return await _generate(ctx, report["id"], style)


async def _generate(
    ctx: report_tool_context.Ctx, report_id: int, style: str | None, *, shorten: bool = False
) -> dict:
    try:
        options = {"shorten": True} if shorten else {}
        ctx.report = await reports.generate(ctx.user_id, report_id, style, **options)
    except ReportError as e:
        if e.code == reports.NOT_SHORTER:
            return {"unchanged": e.message}
        return {"error": e.message}
    content = ctx.report.get("content") or {}
    if ctx.report["status"] != "ready":
        return {"error": content.get("error") or "보고서 문장을 만들지 못했습니다."}
    ctx.written = True
    return {
        "status": ctx.report["status"],
        "summary": [s["text"] for s in content.get("summary") or []][:3],
        "limits": content.get("limits") or [],
        **({"shortened": True} if shorten else {}),
    }


async def revise_text(ctx: report_tool_context.Ctx, style: str = "") -> dict:
    from app.agent import report_tools

    if not report_tools.ASKS_REVISE.search(ctx.question):
        return {"error": "사용자가 보고서 문장 수정을 요청하지 않았습니다."}
    report = await report_tool_context.current_report(ctx)
    if not report or report["status"] != "ready":
        return {"error": "아직 만든 보고서가 없습니다. write_report 를 먼저 부르세요"}
    return await _generate(
        ctx,
        report["id"],
        style or ctx.question,
        shorten=bool(report_tools.ASKS_SHORTER.search(ctx.question)),
    )


async def decline_offer(ctx: report_tool_context.Ctx) -> dict:
    ctx.declined = True
    return {"ok": True}
