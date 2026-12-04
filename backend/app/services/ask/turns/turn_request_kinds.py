"""채팅의 요청 유형과 이어 묻기의 공통 표현을 정의한다."""

from __future__ import annotations

NEW, CHANGE, CHART, SUMMARY, REPLY, UNCLEAR, REPORT = (
    "new",
    "change",
    "chart",
    "summary",
    "reply",
    "unclear",
    "report",
)

FOLLOW_LEAD = r"(?:그럼|그러면|그렇다면|그리고|혹시)?\s*"
