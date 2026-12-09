"""값이 적재되지 않은 표를 KOSIS 에서 바로 받아 적재한다 (12/09 세진: 방법 D).

검색 목록(catalog.table_meta · 임베딩)에는 있는데 값(raw.stat_value)이 없는 표가 있다
(예: 법무부 1993~2009 월별 입국자 DT_091_111_2009_S005). 계획이 그 표를 고르면 칸 고르기가
실패하고 다른 표의 '가장 가까운 시점'으로 넘어가 묻지 않은 값이 답이 됐다 (홀드아웃 T-073).

예전 /ask 경로(services/qa/service.py)가 쓰던 바로 받기(table_cache.fetch_now)를 askflow 에도
쓴다: 표 하나를 KOSIS 에서 받아 적재하고, 표 정보 캐시를 비워 바로 읽게 한다. 못 받으면
(너무 큼 · 시간 초과 · 실패) 적재 대기열에 넣고 지금 질문은 지금 있는 표로 답한다.
ASKFLOW_FETCH_MISSING=0 이면 끈다.
"""

from __future__ import annotations

import logging
import os

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.askflow import table_detail, tables
from app.askflow.exec import catalog
from app.core.db import SessionLocal
from app.services.statistics import load_queue, table_cache

logger = logging.getLogger(__name__)

ENABLED = os.environ.get("ASKFLOW_FETCH_MISSING", "1") != "0"
_loaded: set[str] = set()


def clear_caches() -> None:
    """적재 뒤 표 정보 캐시를 비운다 (없던 표를 '없음'으로 기억한 캐시 포함)."""
    for fn in (
        catalog.tbl_key,
        catalog.axes,
        catalog.periods,
        catalog.region_names,
        catalog.units,
        catalog.cells_with_values,
        table_detail.detail,
        table_detail.compact,
        tables.describe,
        tables.brief,
        tables.meta,
    ):
        fn.cache_clear()


async def analyze(tbl_id: str) -> None:
    """받은 표가 들어간 파티션의 통계를 새로 만든다 (12/09).

    작은 표는 raw.stat_value_small 의 하위 파티션에 들어가는데 적재 뒤 통계를 다시 만들지 않는다.
    통계가 '1줄'인 채로 남으면 그 표를 읽는 질의가 중첩 반복으로 짜여 멈춘다 (S005 10만 줄:
    cells_with_values 가 10분 넘게 끝나지 않아 T-057 · T-073 이 시간 초과).
    """
    try:
        async with SessionLocal() as s:
            part = (
                await s.execute(
                    text(
                        "select v.tableoid::regclass::text from raw.stat_value v"
                        " join catalog.stat_table t on t.tbl_key = v.tbl_key"
                        " where t.tbl_id = :t limit 1"
                    ),
                    {"t": tbl_id},
                )
            ).scalar()
            if part:
                await s.execute(text(f"ANALYZE {part}"))
                await s.commit()
    except Exception as e:  # noqa: BLE001 — 통계를 못 만들어도 값은 적재돼 있다
        logger.warning("%s: 적재 뒤 통계 갱신 실패: %s", tbl_id, type(e).__name__)


async def ensure_loaded(tbl_id: str) -> str | None:
    """표 값이 DB에 없으면 KOSIS 에서 받아 적재한다.

    Returns:
        칸 고르기 기록에 남길 말. 이미 있던 표 · 끈 경우 · 검색 목록에도 없는 표면 None.
    """
    if not ENABLED or not tbl_id or tbl_id in _loaded:
        return None
    try:
        if tbl_id in await load_queue.loaded([tbl_id]):
            _loaded.add(tbl_id)
            return None
        info = await load_queue.table_info(tbl_id)
    except load_queue.UnknownTable:
        return None
    except Exception as e:  # noqa: BLE001 — 적재 확인이 안 되면 지금처럼 있는 표로만 답한다
        logger.warning("%s: 적재 여부 확인 실패 → 바로 받기 건너뜀: %s", tbl_id, type(e).__name__)
        return None
    step: dict = {"tbl_id": tbl_id}
    outcome = await table_cache.fetch_now(tbl_id, info["org_id"], step)
    if outcome == "loaded":
        _loaded.add(tbl_id)
        await analyze(tbl_id)
        clear_caches()
        logger.info("%s: 값이 없던 표를 KOSIS 에서 받아 적재 (%s ms)", tbl_id, step.get("fetch_ms"))
        return f"{tbl_id}: 값이 적재되지 않은 표라 KOSIS 에서 받아 적재함"
    try:
        await load_queue.enqueue(tbl_id, "question")
    except (load_queue.UnknownTable, SQLAlchemyError) as e:
        logger.warning("%s: 적재 대기열에 넣지 못함: %s", tbl_id, type(e).__name__)
    logger.info("%s: 바로 받지 못함(%s) → 적재 대기열", tbl_id, outcome)
    return (
        f"{tbl_id}: 값이 적재되지 않은 표 — KOSIS 에서 바로 받지 못해({outcome}) 적재 대기열에 넣음"
    )
