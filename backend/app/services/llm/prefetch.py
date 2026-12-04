"""검색 조건과 지표 분해를 질문 해석과 함께 시작해 한 요청 안에서 공유한다."""

import asyncio
import copy
import re
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

SLOTS = "slots"
PLAN = "plan"  # 질문 분해 (services/qa/asked.py): 무엇을 몇 개 물었나

_tasks: ContextVar[dict[tuple[str, str], asyncio.Task] | None] = ContextVar(
    "prefetch_tasks", default=None
)


def _key(question: str) -> str:
    return re.sub(r"\s+", " ", question or "").strip()


@asynccontextmanager
async def request():
    tasks: dict[tuple[str, str], asyncio.Task] = {}
    token = _tasks.set(tasks)
    try:
        yield
    finally:
        pending = [task for task in tasks.values() if not task.done()]
        for task in pending:
            task.cancel()
        _tasks.reset(token)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def usable() -> bool:
    from app.services.llm import search_llm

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
