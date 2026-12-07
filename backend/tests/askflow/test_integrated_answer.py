import asyncio

import pytest

from app.agent import integrated


@pytest.mark.parametrize("revised", ["서울 98,765명", ""])
def test_failed_rewrite_uses_existing_results_and_discloses_gaps(monkeypatch, revised):
    drafts = iter(["서울 98,765명", revised])
    calls = []

    async def write(user):
        calls.append(user)
        return next(drafts), "test"

    monkeypatch.setattr(integrated, "_write", write)
    monkeypatch.setenv("ASKFLOW_SHOW_DRAFT", "1")
    observations = [
        {
            "tool": "query_statistics",
            "results": [{"label": "출생아 수", "cells": [{"where": "서울", "text": "39,456명"}]}],
            "changed": ["조회 시점 2024년 → 2023년"],
            "missing": ["부산 자료 없음"],
        }
    ]

    answer, _, checks = asyncio.run(integrated._write_checked("서울 39,456명", observations))

    assert len(calls) == 2
    assert "98,765" in calls[1]
    assert "98,765" not in answer
    assert "서울 39,456명" in answer
    assert "2024년 → 2023년" in answer
    assert "부산 자료 없음" in answer
    assert checks[-1]["fallback"] is True
