"""질문 문장만 쓰는 Gemma 호출을 질문 이해(HCX)와 함께 미리 시작해 두기 (11/29).

슬롯 추출(slots.extract)과 복합 판별(composite.is_composite)은 질문 문장 하나만 받아 HCX 질문
이해의 결과를 쓰지 않는데, 질문 이해 → 사전 계산 → 복합 판별 → 통계표 탐색 순서로 차례로
불러 그 시간을 모두 기다렸다. 새 질문이 들어오면 둘을 질문 이해와 함께 시작해 두고, 나중에
같은 질문으로 부르는 곳이 그 결과를 받아 쓴다. 사전 문지기와 통계표 탐색이 같은 질문으로
슬롯 추출을 따로 두 번 부르던 것도 한 번이 된다.

요청 하나(ask_session.handle 의 start) 안에서만 쓰고, 질문 문장이 글자까지 같을 때만 받는다.
Gemma 를 쓸 수 없을 때(설정 없음 · HCX 로 대체 중)는 시작하지 않는다 (HCX 호출 한도는 팀 공유).
미리 한 호출이 실패하면 받는 곳이 지금처럼 직접 부른다.
"""

import asyncio
import copy
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

SLOTS = "slots"
COMPOSITE_GATE = "composite_gate"

_tasks: ContextVar[dict[tuple[str, str], asyncio.Task] | None] = ContextVar(
    "prefetch_tasks", default=None
)


def _key(question: str) -> str:
    return re.sub(r"\s+", " ", question or "").strip()


def start() -> None:
    _tasks.set({})


def usable() -> bool:
    from app.services import search_llm

    return search_llm.is_gemma() and not search_llm.falling_back()


def begin(kind: str, question: str, make: Callable[[], Awaitable[Any]]) -> None:
    """kind 호출을 미리 시작한다. 요청 범위 밖이거나 이미 시작했으면 그대로"""
    tasks = _tasks.get()
    if tasks is None or (kind, _key(question)) in tasks:
        return

    async def run() -> Any:
        try:
            return await make()
        except Exception:  # 받는 곳이 직접 다시 부른다
            return None

    tasks[(kind, _key(question))] = asyncio.create_task(run())


async def take(kind: str, question: str) -> Any:
    """미리 시작한 kind 호출의 결과 (없거나 실패했으면 None). 받는 곳마다 따로 고칠 수 있게 복사"""
    task = (_tasks.get() or {}).get((kind, _key(question)))
    if task is None or task.cancelled():
        return None
    # shield: 받는 쪽 하나가 취소돼도(시간 제한 등) 미리 한 호출은 다른 받는 곳을 위해 계속 돈다
    return copy.deepcopy(await asyncio.shield(task))
