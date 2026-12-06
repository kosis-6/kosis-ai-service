"""새 흐름(askflow) 시험용 /ask/v2 — 기존 /ask 는 그대로 둔다 (12/05).

같은 session_id 로 다시 보내면, 앞 답이 되묻기였을 때 이번 말을 그 답으로 보고 원래 질문과 합친다.
화면을 새 흐름으로 바꾸는 것은 UI 연결 때 설정으로 (기존 경로 유지).
"""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException

from app.api.deps import OptionalUser
from app.askflow import graph, respond, session
from app.askflow.llm import LLMUnavailable
from app.core.stats_db import StatsNotLoadedError
from app.schemas.ask import AskRequest

router = APIRouter(tags=["질문 답변"])
logger = logging.getLogger(__name__)


@router.post("/ask/v2", summary="질문에 답하기 (새 흐름, 시험용)")
async def ask_v2(body: AskRequest, user: OptionalUser) -> dict[str, Any]:
    sid = body.session_id or session.new_id()
    stored = await session.load(body.session_id)
    pending = (stored or {}).get("pending")
    try:
        state = await graph.run(body.question, pending)
    except StatsNotLoadedError as e:
        raise HTTPException(
            503, "통계 자료를 잠시 불러오지 못했습니다. 잠시 후 다시 질문해 주세요."
        ) from e
    except LLMUnavailable as e:
        raise HTTPException(
            502, "답을 만드는 AI 서버에 연결하지 못했습니다. 잠시 후 다시 질문해 주세요."
        ) from e
    resp = await asyncio.to_thread(respond.build, state, sid)
    await session.save(
        sid,
        {
            "status": resp["status"],
            "pending": session.pending_from(state),
            "last_question": resp["question"],
            "user_id": user.id if user else None,
        },
    )
    return resp
