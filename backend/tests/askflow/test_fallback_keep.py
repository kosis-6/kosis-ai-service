"""12/09 ㄹ: 코드 답변은 조회 담당이 끝낼 때 고른 근거(reuse_sources)만 나열한다."""

from app.agent import integrated

OBS = [
    {
        "id": "S2",
        "tool": "query_statistics",
        "results": [
            {"label": "65세 이상 인구", "cells": [{"where": "서울 2023", "text": "1,682,571명"}]}
        ],
    },
    {"id": "C4", "tool": "combine", "label": "노령화지수", "text": "1,937.16", "how": "천 명당"},
    {"id": "C5", "tool": "combine", "label": "노령화지수", "text": "193.72", "how": "100명당"},
]


def test_fallback_lists_only_chosen():
    out = integrated._fallback(OBS, ["S2", "C5"])  # noqa: SLF001
    assert "193.72" in out and "1,937.16" not in out and "1,682,571명" in out


def test_fallback_without_or_unknown_choice_lists_all():
    assert "1,937.16" in integrated._fallback(OBS)  # noqa: SLF001
    assert "1,937.16" in integrated._fallback(OBS, ["X9"])  # noqa: SLF001
