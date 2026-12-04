"""보고서 요청에 필요한 채팅 기록과 현재 초안을 조회한다."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app.agent import report_router
from app.services.presentation import figure
from app.services.reporting import report_compare, reports


class Ctx:
    """한 요청 동안 도구들이 함께 쓰는 상태"""

    def __init__(
        self, sid: str, user_id: int, question: str, saved: dict, turn_no: int | None = None
    ):
        from app.agent import report_tools

        self.sid = sid
        self.user_id = user_id
        self.question = question
        self.saved = saved  # 앞 요청에서 넘어온 report_agent 상태
        self.confirmable: set[int] = set(saved.get("candidates") or [])
        self.session_ids: set[int] = set()
        self.new_candidates: list[int] = []  # 이번 요청에서 처음 본, 확인이 필요한 답
        self.ask_stat_calls = 0
        self.report: dict | None = None
        self.declined = False
        self.turn_no = turn_no
        self.ask_where: dict | None = None  # 만든 보고서에 담기 전 물을 것 (turn_ids · 보고서)
        self.written = False  # 이번 요청에서 보고서를 만들었나 (답을 보고서 글로 보인다)
        self.added_now: list[int] = []
        # 코드가 LLM 대신 정하거나 흐름을 바꾼 곳 (report_agent._rule). trace 의 code_rules
        self.code_rules: list[dict] = []
        # 담기 전에 부른 write_report 의 제목 · 목적. None 이면 부르지 않았다
        # (끝나기 전 만들기 report_agent._write_before_finish 가 쓴다)
        self.write_args: dict | None = None
        pending = saved.get("pending") or {}
        original = pending.get("request") or ""
        offered = bool(
            saved.get("offer_topic")
            and turn_no is not None
            and saved.get("offer_turn") == turn_no
            and report_router.YES.search(question)
            and not report_router.NO.search(question)
        )
        cancelled = bool(report_tools.CANCEL_CONFIRMATION.fullmatch(question))
        writes_now = bool(report_tools.ASKS_WRITE.search(question))
        # 보고서를 만들어 달라는 요청인가. 되물은 뒤의 답("응 넣어" · "다 넣어")에는 만들라는 말이
        # 없으므로 되묻기 전 요청의 뜻을 이어 받는다.
        # 마지막 답이 미루거나("보고서는 나중에") 담기만 하라고 하면 이어받지 않는다
        carried = report_tools.carried_write(saved, question)
        self.wants_write = (
            not cancelled
            and not report_tools.DEFERS_WRITE.search(question)
            and (
                writes_now or ((carried or offered) and not report_tools.ADD_ONLY.search(question))
            )
        )
        self.wants_add = not cancelled and bool(
            report_tools.ASKS_ADD.search(question)
            or report_tools.ASKS_ADD.search(original)
            or self.confirmable
            or offered
        )
        self.corrects_add = not cancelled and bool(
            report_tools.CORRECTION.search(question) or report_tools.CORRECTION.search(original)
        )
        self.previous_items = list(saved.get("last_added") or []) if self.corrects_add else []


def _label(response: dict) -> str | None:
    """지표 여럿을 함께 물은 답은 지표 이름을 ' · '로 잇는다"""
    names = [f.get("label") for f in figure.figures(response) if f.get("label")]
    return " · ".join(names) or None


def _value(response: dict) -> str | None:
    shown = [
        report_compare.value_text({"figure": f})
        for f in figure.figures(response)
        if f.get("value") is not None
    ]
    return " · ".join(shown) or None


# 값 목록에 적을 줄 수 상한 (17개 시도 순위 · 긴 추이도 문맥을 많이 쓰지 않게)
MAX_VALUE_ROWS = 20


def _values(response: dict) -> str | None:
    """여러 해 · 여러 지역 답의 값 전부를 코드가 쓴 글로 ("2023년 9,386,034명 · 2024년 …").
    value 는 대표 값 하나(추이면 마지막 해)라, 이것이 없으면 에이전트가 중간 해의 값이 없다고 보고
    다시 조회한다. 줄이 하나뿐이면 value 로 충분해 None"""
    shown = []
    for fig in figure.figures(response):
        rows = [r for r in fig.get("rows") or [] if r.get("value") is not None]
        if len(rows) < 2:
            continue
        unit = "%" if fig.get("kind") == "parts" else str(fig.get("unit") or "")
        shown += [f"{r.get('label')} {report_compare._fmt(r['value'], unit)}" for r in rows]
    if not shown:
        return None
    if len(shown) > MAX_VALUE_ROWS:
        shown = shown[:MAX_VALUE_ROWS] + [f"외 {len(shown) - MAX_VALUE_ROWS}개"]
    return " · ".join(shown)


def _turn_row(r: dict) -> dict:
    resp = r["response"] or {}
    row = {
        "turn_id": r["id"],
        "question": r["question"],
        "label": _label(resp),
        "value": _value(resp),
        "reportable": bool(resp.get("reportable")),
    }
    if values := _values(resp):
        row["values"] = values
    return row


async def session_turns(ctx: Ctx, limit: int = 20) -> list[dict]:
    """이 대화의 답들 (최근 limit 개). 에이전트에게 보여 줄 목록"""
    from app.core.db import engine

    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "select id, message as question, response from app.chat_turns"
                " where session_id = :sid and user_id = :uid"
                " and coalesce(request_type, '') <> 'report'"
                " order by turn_no desc, id desc limit :limit"
            ),
            {"sid": ctx.sid, "uid": ctx.user_id, "limit": limit},
        )
        out = [_turn_row(dict(r)) for r in rows.mappings().all()][::-1]
    ctx.session_ids = {t["turn_id"] for t in out}
    return out


async def describe(ctx: Ctx, turn_ids: list[int]) -> list[dict]:
    """확인을 기다리는 답들의 이름 · 값 (에이전트가 무엇을 담을지 알도록)"""
    if not turn_ids:
        return []
    from app.core.db import engine

    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "select id, message as question, response from app.chat_turns"
                " where user_id = :uid and id = any(:ids)"
            ),
            {"uid": ctx.user_id, "ids": list(turn_ids)},
        )
        return [_turn_row(dict(r)) for r in rows.mappings().all()]


async def current_report(ctx: Ctx) -> dict | None:
    if ctx.report is not None:
        return ctx.report
    ctx.report = await reports.latest_for_conversation(ctx.user_id, ctx.sid)
    return ctx.report


def report_view(report: dict | None) -> dict | None:
    """에이전트에게 보여 줄 보고서 요약 (snapshot 전체는 주지 않는다)"""
    if not report:
        return None
    return {
        "id": report["id"],
        "title": report["title"],
        "status": report["status"],
        "items": [
            {
                "turn_id": i["turn_id"],
                "label": _label(i["snapshot"]) or i["snapshot"].get("question"),
                "value": _value(i["snapshot"]),
            }
            for i in report["items"]
        ],
    }


# ---- 도구 ---------------------------------------------------------------------------
async def find_turns(ctx: Ctx, text_: str = "", **args: Any) -> dict:
    """이 대화의 답에서 찾기. 보고서는 한 대화의 답으로만 만든다: 다른 대화는 찾지 않는다"""
    from app.agent import report_tools

    # 프롬프트는 {"text": ...}로 보내라고 한다 (text 는 이 모듈의 SQL 함수 이름이라 text_ 로 받는다)
    text_ = str(args.get("text") or text_ or "")
    words = [w for w in report_tools.WORD.findall(text_) if w not in report_tools.STOP]
    turns = await session_turns(ctx)
    hits = [
        t
        for t in turns
        if not words or any(w in (t["label"] or t["question"] or "") for w in words)
    ]
    out: dict[str, Any] = {"candidates": hits[-5:]}
    if not hits:
        out["note"] = (
            "이 대화에서 찾지 못했습니다. 다른 대화의 답은 담을 수 없습니다 (refuse other_talk)"
        )
    return out
