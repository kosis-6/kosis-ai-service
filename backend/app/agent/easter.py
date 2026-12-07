"""장난 질문: "이 세상에서 누가 제일 예쁘니?" (12/07 세진, 기본 꺼짐 — EASTER_EGG=1 일 때만).

1. 정규식으로 '예쁘다 · 아름답다' 꼴의 말이 있는지만 본다 (값싼 거르기, 판단 아님)
2. 걸리면 Jev 에게 "누가 가장 예쁜지(아름다운지) 묻는 말인가"를 묻는다 — 판단은 Jev
3. 예 · 확신도 MIN_CONFIDENCE 이상이면 조회 없이 정해 둔 답 (인사 · 잡담 chat 과 같은 모양)
Jev 를 못 쓰거나 '아니오'면 지금 흐름 그대로 간다. 통계 질문 흐름에는 아무것도 바꾸지 않는다.
"""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any

from app.askflow import jev

logger = logging.getLogger(__name__)

ENABLED = os.environ.get("EASTER_EGG", "0") == "1"
PATTERN = re.compile(r"이쁘|예쁘|이뻐|예뻐|이쁜|예쁜|이쁨|예쁨|이쁠|예쁠|아름다|아름답")
MIN_CONFIDENCE = 0.7
ANSWER = "그건 바로~~~ 윤지연! ✨ ✨ ✨ ✨ ✨ ✨ ✨ ✨ ✨🪞👸💎✨ ✨ ✨ ✨ ✨ ✨ ✨ ✨ ✨ ✨"

QUESTION = {
    "prettiest": {
        "instructions": (
            "A Korean population-statistics chatbot receives the new message. Is the user "
            "playfully asking who is the most beautiful or pretty person (for example "
            "'이 세상에서 누가 제일 예쁘니?', '누가 제일 아름다워?')?"
        ),
        "criteria": {
            "yes": "Yes: asks who is the prettiest or most beautiful person.",
            "no": (
                "No: anything else, including statistics requests that only use the word "
                "(e.g. a pretty chart) or asking about a place or thing."
            ),
        },
    }
}


async def asks_prettiest(question: str) -> tuple[bool, dict[str, Any]]:
    """→ (장난 질문인가, 기록). 정규식에 안 걸리면 Jev 를 부르지 않는다"""
    if not (ENABLED and PATTERN.search(question)):
        return False, {}
    try:
        got, model = await jev.choose(f"new message: {question}", QUESTION)
    except jev.JevUnavailable as e:
        logger.info("장난 질문 확인 못 함 → 보통 흐름: %s", e)
        return False, {"easter_skipped": str(e)[:200]}
    c = got["prettiest"]
    hit = c.choice == "yes" and (c.confidence or 0) >= MIN_CONFIDENCE
    return hit, {"easter": c.choice, "easter_confidence": c.confidence, "model": model}


def reply(sid: str, question: str, trace: dict[str, Any], start: float, screen: bool):
    """→ (응답, 세션 기록에 넣을 턴). 응답 모양은 integrated.handle 의 chat 갈래와 같다"""
    out: dict[str, Any] = {
        "session_id": sid,
        "question": question,
        "route": "chat",
        "relation": "new",
        "status": "chat",
        "answer": ANSWER,
        "full_answer": True,
        "sources": [],
        "tables": None,
        "chart": None,
        "charts": None,
        "trace": {
            "route": {"route": "chat", "relation": "new", "by": "easter"} | trace,
            "agent": [],
            "agent_tools": [],
            "writer": {"model": "fixed", "checks": []},
            "engine_calls": 0,
            "agent_ms": round((time.perf_counter() - start) * 1000),
        },
    }
    if screen:
        out |= {"engine_states": {}, "ask": None, "lookups": []}
    turn = {"user": question, "answer": ANSWER, "asked": False, "evidence": []}
    return out, turn
