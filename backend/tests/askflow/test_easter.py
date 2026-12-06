"""장난 질문 (agent/easter.py): 정규식 거르기 → Jev 판단 → 정해 둔 답. Jev 는 가짜."""

import asyncio
import time

import pytest

from app.agent import easter, integrated, integrated_screen
from app.askflow.jev import Choice, JevUnavailable


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(easter, "ENABLED", True)
    fake = {"calls": [], "answer": ("yes", 0.95)}

    async def choose(state, qs):
        fake["calls"].append(state)
        return {"prettiest": Choice(*fake["answer"], {})}, "fake"

    monkeypatch.setattr(easter.jev, "choose", choose)
    return fake


def _ask(q):
    return asyncio.run(easter.asks_prettiest(q))


def test_regex_miss_does_not_call_jev(on):
    assert _ask("서울 인구 알려줘")[0] is False and on["calls"] == []


@pytest.mark.parametrize(
    "q", ["이 세상에서 누가 제일 예쁘니?", "누가 제일 이뻐?", "누가 제일 아름다워?"]
)
def test_regex_hit_and_jev_yes(on, q):
    hit, trace = _ask(q)
    assert hit is True and trace["easter"] == "yes" and len(on["calls"]) == 1


def test_jev_no_or_low_confidence_goes_normal(on):
    on["answer"] = ("no", 0.9)
    assert _ask("예쁜 그래프로 서울 인구 보여줘")[0] is False
    on["answer"] = ("yes", 0.5)
    assert _ask("누가 제일 예뻐?")[0] is False


def test_jev_unavailable_goes_normal(monkeypatch):
    monkeypatch.setattr(easter, "ENABLED", True)

    async def boom(state, qs):
        raise JevUnavailable("키 없음")

    monkeypatch.setattr(easter.jev, "choose", boom)
    assert _ask("누가 제일 예뻐?")[0] is False


def test_off_by_default(monkeypatch):
    monkeypatch.setattr(easter, "ENABLED", False)
    assert _ask("누가 제일 예뻐?")[0] is False


def test_reply_fits_screen_and_history():
    out, turn = easter.reply("S", "누가 제일 예뻐?", {"easter": "yes"}, time.perf_counter(), True)
    assert out["answer"] == easter.ANSWER and out["status"] == "chat"
    res = integrated_screen.to_screen(out)  # 화면 모양으로 바뀌는지
    assert res["status"] == "chat" and res["answer"] == easter.ANSWER
    assert turn["answer"] == easter.ANSWER and turn["asked"] is False


def test_handle_returns_fixed_answer_without_routing(on, monkeypatch):
    async def no_route(*a, **k):
        raise AssertionError("갈래 고르기까지 가면 안 됨")

    monkeypatch.setattr(integrated.router, "choose", no_route)
    integrated._sessions.pop("E1", None)  # noqa: SLF001
    out = asyncio.run(integrated.handle("E1", "이 세상에서 누가 제일 예쁘니?"))
    assert out["answer"] == easter.ANSWER
    assert integrated._sessions["E1"]["history"][-1]["answer"] == easter.ANSWER  # noqa: SLF001
    integrated._sessions.pop("E1", None)  # noqa: SLF001
