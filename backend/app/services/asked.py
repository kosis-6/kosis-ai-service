"""질문 분해: 무엇을 몇 개 물었는가를 맨 앞에서 한 번 정한다.

'2020년 서울 출생아 수랑 1인 가구 수'는 지표 둘(출생아 수 · 1인 가구 수)에 공통 조건(서울 ·
2020년)이다. 지금까지는 단계마다 따로 셌다: 질문 이해(HCX)는 사전 지표 이름을 글에서 찾고, 사전
게이트는 질문 전체를 지표 하나로 읽어 첫 표 하나에만 견줬고(11/29: '1인 가구' 칸이 출생아 수
표에 없다며 계산한 두 값을 버렸다), 계산 계획(agent/plan.py)은 통계표 찾기에 들어가서야 돌았다.

계산 계획을 질문 이해와 함께 미리 시작하고(prefetch.PLAN), 뒤 단계(사전 게이트 · 통계표 찾기)가
같은 계획을 받아 쓴다. 몇 개인지는 계획이 정한다. 계획이 없으면(Gemma 를 못 씀 · 실패) 질문
이해가 찾은 사전 지표 이름을 대상으로 쓴다.

  begin(question)          계획을 미리 시작 (요청 안에서 한 번)
  plan(question)           계획 (미리 한 것이 있으면 그것, 없으면 지금 부름 · 보정까지)
  targets(question, ...)   물은 대상 목록 [{name, span, scope, override}]
  match(parts, targets)    사전 답의 지표별 값 ↔ 물은 대상
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from app.services import indicators, prefetch

logger = logging.getLogger(__name__)


def begin(question: str) -> None:
    from app.agent import plan as planner

    if not prefetch.usable():
        return
    prefetch.begin(prefetch.PLAN, question, lambda: planner.call(question))


async def raw_plan(question: str) -> dict[str, Any] | None:
    """보정 전 계획. 미리 시작한 것이 있으면 그 결과 (없거나 실패했으면 None)"""
    return await prefetch.take(prefetch.PLAN, question)


async def plan(question: str, *, call: bool = True) -> dict[str, Any] | None:
    """보정까지 한 계획. call=False 면 미리 시작한 것만 쓴다 (LLM 을 새로 부르지 않음)"""
    from app.agent import plan as planner

    raw = await raw_plan(question)
    if raw is None and call:
        try:
            raw = await planner.call(question)
        except Exception as e:
            logger.info("질문 분해 계획 실패: %s", e)
            return None
    if raw is None:
        return None
    try:
        return planner.correct(question, copy.deepcopy(raw))
    except Exception:
        logger.exception("질문 분해 계획 보정 실패")
        return None


def _name(ind: dict[str, Any]) -> str | None:
    from app.agent import plan as planner

    return (
        ind.get("dict")
        or planner.dict_name(ind.get("span"))
        or planner.dict_name(ind.get("search"))
    )


def targets(p: dict[str, Any] | None, parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """물은 대상. 계획이 있으면 계획의 지표 (범위 밖 포함), 없으면 질문 이해가 찾은 사전 지표"""
    if p and p.get("indicators"):
        return [
            {
                "name": _name(i),
                "span": i.get("span") or i.get("search") or "",
                "scope": i.get("scope") or "in",
                "override": i.get("override") or {},
                "from": "plan",
            }
            for i in p["indicators"]
        ]
    names = parsed.get("indicators") or [parsed.get("indicator")]
    return [
        {"name": n, "span": n, "scope": "in", "override": {}, "from": "parsed"} for n in names if n
    ]


def _same(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    na, nb = indicators._norm(a), indicators._norm(b)
    ca, cb = indicators.canonical_name(a), indicators.canonical_name(b)
    # 포함 매칭은 하지 않는다 ('다문화 출생아 수'가 '출생아 수'에 붙는 위험)
    return na == nb or (bool(ca) and ca == cb)


def match(
    parts: list[dict[str, Any]], asked: list[dict[str, Any]]
) -> tuple[list[tuple[dict, dict | None]], list[dict]]:
    """사전 답의 지표별 값 → 물은 대상. (값마다 (값, 대상 또는 None), 값이 없는 대상)"""
    left = list(asked)
    pairs = []
    for part in parts:
        name = part.get("indicator") or part.get("subject")
        hit = next(
            (t for t in left if _same(t["name"], name) or _same(t["span"], name)),
            None,
        )
        if hit is not None:
            left.remove(hit)
        pairs.append((part, hit))
    return pairs, left
