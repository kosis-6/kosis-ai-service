from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from app.services.statistics import load_queue, table_cache

logger = logging.getLogger(__name__)

ENABLED = os.environ.get("ASKFLOW_FETCH_MISSING", "1") != "0"
MAX_PER_QUESTION = 3
_loaded: set[str] = set()


@dataclass
class Budget:
    """한 질문에서 KOSIS에서 받을 수 있는 남은 표 수."""

    left: int = MAX_PER_QUESTION


async def ensure_loaded(tbl_id: str, budget: Budget | None) -> str | None:
    """고른 표의 값이 DB에 없으면 KOSIS에서 받아 적재한다.

    검색 목록(catalog.table_meta)에는 있는데 값(raw.stat_value)이 없는 표를 계획이나 값 다시 찾기가
    골랐을 때만 받는다. 후보 표를 한꺼번에 묻는 차례는 budget 없이 불러 받지 않는다. 한 질문에서
    MAX_PER_QUESTION 개를 넘으면 받지 않고 대기열에만 넣는다. 받기 · 대기열 · 못 받은 표 기억 ·
    적재 뒤 캐시 비우기는 table_cache.ensure_loaded 가 맡는다.

    Args:
        tbl_id: 고른 표 id.
        budget: 이 질문에서 남은 받기 수. None 이면 받지 않는다.

    Returns:
        칸 고르기 기록에 남길 말. 이미 있던 표 · 받지 않는 차례 · 검색 목록에 없는 표면 None.
    """
    if not ENABLED or budget is None or not tbl_id or tbl_id in _loaded:
        return None
    try:
        if tbl_id in await load_queue.loaded([tbl_id]):
            _loaded.add(tbl_id)
            return None
        if budget.left <= 0:
            await load_queue.enqueue(tbl_id, "question")
            return (
                f"{tbl_id}: 값이 적재되지 않은 표 — 한 질문에서 받는 표 {MAX_PER_QUESTION}개를 넘어"
                " 적재 대기열에만 넣음"
            )
    except load_queue.UnknownTable:
        return None
    except SQLAlchemyError as e:
        logger.warning("%s: 적재 여부 확인 실패 → 바로 받기 건너뜀: %s", tbl_id, type(e).__name__)
        return None
    budget.left -= 1
    step: dict = {}
    outcome = await table_cache.ensure_loaded(tbl_id, step)
    if step.get("fetch_skipped") or outcome == "unlisted":
        budget.left += 1
    if outcome == "unlisted":
        return None
    if outcome == "loaded":
        _loaded.add(tbl_id)
        logger.info("%s: 값이 없던 표를 KOSIS 에서 받아 적재 (%s ms)", tbl_id, step.get("fetch_ms"))
        return f"{tbl_id}: 값이 적재되지 않은 표라 KOSIS 에서 받아 적재함"
    logger.info("%s: 바로 받지 못함(%s) → 적재 대기열", tbl_id, outcome)
    return (
        f"{tbl_id}: 값이 적재되지 않은 표 — KOSIS 에서 바로 받지 못해({outcome}) 적재 대기열에 넣음"
    )
