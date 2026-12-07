"""새 흐름의 대화 상태: 되묻기를 했으면 그 질문 · 되물은 말을 기다림(pending)으로 둔다 (12/05).

저장은 기존 대화 상태 표(app.chat_sessions)를 같이 쓰되 키 앞머리를 'flow:' 로 달리해
기존 /ask 대화('ask:')와 섞이지 않게 한다. 1시간이 지나면 이어받지 않는다.
다음 말이 오면 갈래 나누기(route_follow)가 원래 질문과 합친다.
"""

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

KEEP = timedelta(hours=1)
PREFIX = "flow:"


def new_id() -> str:
    return secrets.token_urlsafe(12)


def pending_from(state: dict) -> dict | None:
    """되묻기로 끝났으면 다음 말과 합칠 재료: 원래 질문 + 되물은 말(정의 제안 · 선택지 포함)"""
    ans = state.get("answer") or {}
    if ans.get("status") != "clarify":
        return None
    c = ans.get("clarify") or {}
    ask = ans.get("text") or ""
    proposal = c.get("proposal")
    if proposal:
        ask += f"\n(제안한 정의: {json.dumps(proposal, ensure_ascii=False)})"
    if c.get("options"):
        ask += "\n(선택지: " + " / ".join(map(str, c["options"])) + ")"
    question = (state.get("route") or {}).get("question_full") or state.get("question")
    return {"question": question, "ask": ask, "kind": c.get("kind") or "route"}


async def load(session_id: str | None) -> dict | None:
    if not session_id:
        return None
    from app.core.db import engine
    from app.services.ask import dialog

    async with engine.begin() as conn:
        await dialog._ensure(conn)
        row = (
            await conn.execute(
                text("select slots, updated_at from app.chat_sessions where session_id = :k"),
                {"k": PREFIX + session_id},
            )
        ).first()
    if row is None or not isinstance(row.slots, dict):
        return None
    if datetime.now(UTC) - row.updated_at > KEEP:
        return None
    return row.slots


async def save(session_id: str, data: dict[str, Any]) -> None:
    from app.core.db import engine
    from app.services.ask import dialog

    async with engine.begin() as conn:
        await dialog._ensure(conn)
        await conn.execute(
            text(dialog.UPSERT),
            {
                "session_id": PREFIX + session_id,
                "status": data.get("status"),
                "family_id": None,
                "slots": json.dumps(data, ensure_ascii=False, default=str),
                "asked": None,
                "turns": 0,
            },
        )
