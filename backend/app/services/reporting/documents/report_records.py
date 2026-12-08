from __future__ import annotations

import json

from sqlalchemy import text

from app.services.presentation import charts, figure
from app.services.reporting import reports
from app.services.reporting.report_overview import DEFAULT_TITLE


async def _report(conn, user_id: int, report_id: int, lock: bool = False) -> dict | None:
    row = await conn.execute(
        text(
            "select id, user_id, session_id, title, purpose, status, content, created_at,"
            " updated_at from app.reports where id = :rid and user_id = :uid"
            + (" for update" if lock else "")
        ),
        {"rid": report_id, "uid": user_id},
    )
    found = row.mappings().first()
    return dict(found) if found else None


async def _items(conn, report_id: int) -> list[dict]:
    rows = await conn.execute(
        text(
            "select turn_id, sort_order, snapshot, added_at from app.report_items"
            " where report_id = :rid order by sort_order, added_at"
        ),
        {"rid": report_id},
    )
    return [dict(r) for r in rows.mappings().all()]


async def _touch(conn, report_id: int) -> None:
    """항목이 바뀌면 이전 생성 결과는 더 이상 맞지 않는다."""
    await conn.execute(
        text(
            "update app.reports set updated_at = now(), content = null, status = 'draft'"
            " where id = :rid"
        ),
        {"rid": report_id},
    )


async def _turn(conn, user_id: int, turn_id: int) -> dict:
    row = await conn.execute(
        text(
            "select id, session_id, message as question, response, created_at from app.chat_turns"
            " where id = :tid and user_id = :uid"
        ),
        {"tid": turn_id, "uid": user_id},
    )
    turn = row.mappings().first()
    if turn is None:
        raise reports.ReportError(
            reports.NOT_FOUND, "그 답을 찾지 못했습니다. 30일이 지났거나 지운 대화입니다."
        )
    response = turn["response"] or {}
    # 통합판 답은 그래프 대신 조회 결과(report_data)로 담는다 (인사이트 보고서)
    if not response.get("reportable") or not (
        figure.figures(response) or response.get("report_data")
    ):
        raise reports.ReportError(
            reports.NOT_REPORTABLE,
            reports.UNREPORTABLE.get(response.get("unreportable"), reports.NO_FIGURE),
        )
    return dict(turn)


async def _add(
    conn, user_id: int, report_id: int, turn_id: int, chart_view: str | None = None
) -> bool:
    """담았으면 True, 이미 있으면 False."""
    have = await conn.execute(
        text(
            "select count(*) as n, coalesce(max(sort_order), -1) as last,"
            " bool_or(turn_id = :tid) as dup from app.report_items where report_id = :rid"
        ),
        {"rid": report_id, "tid": turn_id},
    )
    n, last, dup = have.one()
    if dup:
        return False
    if n >= reports.MAX_ITEMS:
        raise reports.ReportError(
            reports.FULL, f"보고서에는 결과를 {reports.MAX_ITEMS}개까지 담을 수 있습니다."
        )
    turn = await _turn(conn, user_id, turn_id)
    held = await conn.execute(
        text("select snapshot from app.report_items where report_id = :rid"), {"rid": report_id}
    )
    counted = sum(max(1, len(figure.figures(s))) for (s,) in held.all())
    if counted + len(figure.figures(turn["response"])) > reports.MAX_ITEMS:
        raise reports.ReportError(
            reports.FULL, f"보고서에는 수치를 {reports.MAX_ITEMS}개까지 담을 수 있습니다."
        )
    await _same_talk(conn, report_id, turn["session_id"])
    snapshot = reports.snapshot_of(turn)
    chart_view = await _redrawn_view(conn, user_id, turn) or chart_view
    if chart_view and (chart := snapshot.get("chart")) and charts.view_fits(chart, chart_view):
        snapshot["chart"] = {**chart, "view": chart_view}
        reports.same_first(snapshot)
    await conn.execute(
        text(
            "insert into app.report_items (report_id, turn_id, sort_order, snapshot)"
            " values (:rid, :tid, :ord, cast(:snap as jsonb))"
        ),
        {
            "rid": report_id,
            "tid": turn_id,
            "ord": last + 1,
            "snap": json.dumps(snapshot, ensure_ascii=False, default=str),
        },
    )
    return True


async def _redrawn_view(conn, user_id: int, turn: dict) -> str | None:
    """이 답의 그래프를 뒤에서 말로 다시 그렸으면('원그래프로 보여줘') 마지막에 그린 모양.

    표로 본 것은 그래프를 빼 달라는 말이 아니다: 값은 보고서의 표에 늘 있다.
    """
    if not (turn["response"] or {}).get("chart"):
        return None
    return await conn.scalar(
        text(
            "select t.response->'chart'->>'view' from app.chat_turns t, app.chat_turns o"
            " where o.id = :tid and t.session_id = o.session_id and t.user_id = :uid"
            " and t.id > o.id and t.response->>'request_type' = 'chart'"
            " and (t.response->'chart') - 'view' = (o.response->'chart') - 'view'"
            " and t.response->'chart'->>'view' <> 'table'"
            " order by t.id desc limit 1"
        ),
        {"tid": turn["id"], "uid": user_id},
    )


async def _same_talk(conn, report_id: int, session_id: str) -> None:
    """보고서는 한 대화의 답으로만 만든다: 대화창의 [보고서]에서 그 대화의 답을 골라 만든다.

    보고서의 대화는 담긴 답에서 정해진다 (아직 없으면 이 답의 대화로).
    """
    row = await conn.execute(
        text("select session_id from app.reports where id = :rid"), {"rid": report_id}
    )
    current = row.scalar()
    if current is None:
        await conn.execute(
            text("update app.reports set session_id = :sid where id = :rid"),
            {"sid": session_id, "rid": report_id},
        )
    elif current != session_id:
        raise reports.ReportError(reports.OTHER_TALK, reports.OTHER_TALK_MESSAGE)


def _talk_of(turns: list[dict], asked: str | None) -> str | None:
    """고른 답들의 대화.

    여러 대화가 섞였거나 화면이 보낸 대화와 다르면 거절한다.
    """
    talks = {t["session_id"] for t in turns}
    if len(talks) > 1 or (asked and talks and asked not in talks):
        raise reports.ReportError(reports.OTHER_TALK, "보고서에는 한 대화의 답만 담을 수 있습니다.")
    return next(iter(talks), None) or asked


async def _full(conn, user_id: int, report_id: int) -> dict:
    report = await _report(conn, user_id, report_id)
    if report is None:
        raise reports.ReportError(reports.NOT_FOUND, "보고서가 없습니다.")
    report.pop("user_id", None)
    report["title"] = _shown_title(report["title"], (report.get("content") or {}).get("title"))
    report["items"] = await _items(conn, report_id)
    return report


def _shown_title(title: str, made: str | None) -> str:
    """사용자가 정한 제목.

    정하지 않았으면 만든 보고서가 내용에서 정한 제목.
    """
    return made if made and title == DEFAULT_TITLE else title
