from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app.agent import report_router
from app.services.presentation import figure
from app.services.reporting import report_compare, reports


class Ctx:
    """한 요청 동안 도구들이 함께 쓰는 상태."""

    def __init__(
        self, sid: str, user_id: int, question: str, saved: dict, turn_no: int | None = None
    ):
        from app.agent import report_tools

        self.sid = sid
        self.user_id = user_id
        self.question = question
        self.saved = saved
        self.confirmable: set[int] = set(saved.get("candidates") or [])
        self.session_ids: set[int] = set()
        self.new_candidates: list[int] = []
        self.ask_stat_calls = 0
        self.report: dict | None = None
        self.declined = False
        self.turn_no = turn_no
        self.ask_where: dict | None = None
        self.written = False
        self.added_now: list[int] = []
        self.lead_note = ""  # 보고서 글 앞에 덧붙일 코드의 말 (대화 전체로 만들 때 빠진 답)
        self.code_rules: list[dict] = []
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


def _lookup_results(response: dict) -> list[dict]:
    """통합판 답(report_data.lookups)의 결과들. figure 가 없는 답이라 이것으로 이름 · 값을 보인다"""
    data = response.get("report_data") or {}
    return [r for lk in data.get("lookups") or [] for r in lk.get("results") or []]


def _cells_text(response: dict) -> list[str]:
    """통합판 답의 칸 글 ("서울 2023 · 9,386,034명"). 엔진이 쓴 글 그대로 (코드가 계산하지 않음)"""
    return [
        f"{c.get('where')} {c.get('text')}".strip()
        for r in _lookup_results(response)
        for c in r.get("cells") or []
        if c.get("text")
    ]


def _label(response: dict) -> str | None:
    """지표 여럿을 함께 물은 답은 지표 이름을 ' · '로 잇는다"""
    names = [f.get("label") for f in figure.figures(response) if f.get("label")]
    if not names:
        names = list(dict.fromkeys(r["label"] for r in _lookup_results(response) if r.get("label")))
    return " · ".join(names) or None


def _value(response: dict) -> str | None:
    shown = [
        report_compare.value_text({"figure": f})
        for f in figure.figures(response)
        if f.get("value") is not None
    ]
    if not shown and (cells := _cells_text(response)):
        shown = [cells[-1]]  # 대표 값 하나: 마지막 칸 (추이면 마지막 해). 전부는 values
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
    if not shown and len(cells := _cells_text(response)) > 1:
        shown = cells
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
    """이 대화의 답들 (최근 limit 개).

    에이전트에게 보여 줄 목록.
    """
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


async def reportable_turns(ctx: Ctx, limit: int = 50) -> list[tuple[int, int]]:
    """이 대화에서 보고서에 담을 수 있는 답 (turn_id, 차지하는 수치 수), 오래된 것부터.

    담을 수 있는 조건 · 수치 수는 report_records._turn · _add 와 같다.
    """
    from app.core.db import engine

    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "select id, response from app.chat_turns"
                " where session_id = :sid and user_id = :uid"
                " and coalesce(request_type, '') <> 'report'"
                " order by turn_no desc, id desc limit :limit"
            ),
            {"sid": ctx.sid, "uid": ctx.user_id, "limit": limit},
        )
        out = []
        for r in rows.mappings().all():
            resp = r["response"] or {}
            figs = figure.figures(resp)
            if resp.get("reportable") and (figs or resp.get("report_data")):
                out.append((r["id"], max(1, len(figs))))
    return out[::-1]


async def describe(ctx: Ctx, turn_ids: list[int]) -> list[dict]:
    """확인을 기다리는 답들의 이름 · 값 (에이전트가 무엇을 담을지 알도록)."""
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
    content = report.get("content") or {}
    extra = {}
    if content.get("kind") == "insight":
        # 인사이트 보고서: 지금 실린 인사이트 (사용자가 'N번 인사이트'라고 가리킬 때)
        extra = {
            "kind": "insight",
            "insights": [
                {"n": i.get("n") or n, "headline": i.get("headline") or i.get("statement")}
                for n, i in enumerate(content.get("insights") or [], 1)
            ],
        }
    return {
        "id": report["id"],
        "title": report["title"],
        "status": report["status"],
        **extra,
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
    """이 대화의 답에서 찾기.

    보고서는 한 대화의 답으로만 만든다: 다른 대화는 찾지 않는다.
    """
    from app.agent import report_tools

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
